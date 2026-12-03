"""限制 Chromium 的 HTTP 和 HTTPS 出站连接。"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import SplitResult, urlsplit

_HTTP_PORTS = {"http": 80, "https": 443}
_HEADER_LIMIT = 32 * 1024
_BUFFER_SIZE = 64 * 1024
_CONNECT_TIMEOUT = 10
_MAX_CONNECTIONS = 128
_TOKEN = re.compile(rb"[!#$%&'*+\-.^_|~0-9a-zA-Z]+")


def parse_http_url(url: str) -> SplitResult:
    """解析 HTTP(S) 地址并排除 Chromium 与服务端可能解释不同的地址。"""
    if not url or "\\" in url or any(ord(character) <= 32 or ord(character) == 127 for character in url):
        raise ValueError("地址含有无效字符")
    parsed = urlsplit(url)
    if (
        parsed.scheme not in _HTTP_PORTS
        or not parsed.hostname
        or not parsed.hostname.isascii()
        or "%" in parsed.netloc
        or "@" in parsed.netloc
    ):
        raise ValueError("需要不含凭据的 HTTP(S) 地址")
    if parsed.port == 0:
        raise ValueError("无效端口")
    return parsed


@dataclass(frozen=True, slots=True)
class Origin:
    """启动时配置的唯一浏览器站点。"""

    scheme: str
    host: str
    port: int

    @classmethod
    def from_setting(cls, setting: str) -> Origin:
        """验证配置只包含协议、主机名及可选端口。"""
        parsed = parse_http_url(setting)
        if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            raise ValueError("BROWSER_ALLOWED_ORIGIN 需要配置为站点源")
        return cls(parsed.scheme, parsed.hostname or "", parsed.port or _HTTP_PORTS[parsed.scheme])

    @property
    def authority(self) -> str:
        """生成浏览器 CONNECT 使用的显式端口地址。"""
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}"

    @property
    def url(self) -> str:
        """返回标准站点源字符串以供页面和 Cookie 筛选使用。"""
        authority = self.authority
        if self.port == _HTTP_PORTS[self.scheme]:
            authority = authority.rsplit(":", 1)[0]
        return f"{self.scheme}://{authority}"

    def allows(self, url: str) -> bool:
        """校验目标地址是否属于配置站点。"""
        try:
            parsed = parse_http_url(url)
        except ValueError:
            return False
        return (
            parsed.scheme == self.scheme
            and parsed.hostname == self.host
            and (parsed.port or _HTTP_PORTS[parsed.scheme]) == self.port
        )


class OriginProxy:
    """通过仅绑定回环接口的代理限制重定向和后台网络请求。"""

    def __init__(self, origin: Origin) -> None:
        """保存固定目的地和正在处理的连接。"""
        self.origin = origin
        self._server: asyncio.Server | None = None
        self._connections: set[asyncio.Task[Any]] = set()

    async def __aenter__(self) -> OriginProxy:
        """为当前运行器启动内部代理。"""
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0, limit=_HEADER_LIMIT)
        return self

    async def __aexit__(self, *_: object) -> None:
        """关闭监听与已有连接，确保浏览器退出后没有遗留隧道。"""
        if self._server:
            self._server.close()
        tasks = tuple(self._connections)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._server:
            await self._server.wait_closed()

    @property
    def url(self) -> str:
        """返回该进程中 Chromium 可访问的代理地址。"""
        if self._server is None:
            raise RuntimeError("浏览器代理尚未启动")
        return f"http://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"

    async def _handle(self, client: asyncio.StreamReader, client_writer: asyncio.StreamWriter) -> None:
        """验证每条新连接后才允许连接固定目的地。"""
        task = asyncio.current_task()
        if task is not None:
            self._connections.add(task)
        upstream_writer: asyncio.StreamWriter | None = None
        try:
            if len(self._connections) > _MAX_CONNECTIONS:
                await self._reject(client_writer, b"503 Service Unavailable")
                return
            header = await asyncio.wait_for(client.readuntil(b"\r\n\r\n"), timeout=_CONNECT_TIMEOUT)
            request = self._allowed_request(header)
            if request is None:
                await self._reject(client_writer, b"403 Forbidden")
                return
            if not request and self.origin.scheme == "http":
                # Playwright 转发登录 POST 时也对 HTTP 使用 CONNECT，再发送明文 HTTP。
                await self._open_tunnel(client_writer)
                header = await asyncio.wait_for(client.readuntil(b"\r\n\r\n"), timeout=_CONNECT_TIMEOUT)
                request = self._allowed_request(header, inside_http_tunnel=True)
                if not request:
                    await self._reject(client_writer, b"403 Forbidden")
                    return
            upstream, destination_writer = await asyncio.wait_for(
                asyncio.open_connection(self.origin.host, self.origin.port), timeout=_CONNECT_TIMEOUT
            )
            upstream_writer = destination_writer
            if request:
                destination_writer.write(request)
                await destination_writer.drain()
            else:
                await self._open_tunnel(client_writer)
            async with asyncio.TaskGroup() as group:
                group.create_task(self._relay(client, destination_writer))
                group.create_task(self._relay(upstream, client_writer))
        except (OSError, TimeoutError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            # 请求头与正文可能含凭据，连接关闭时只交由浏览器报告网络错误。
            pass
        finally:
            writers = [client_writer] if upstream_writer is None else [client_writer, upstream_writer]
            for writer in writers:
                writer.close()
            try:
                await asyncio.gather(*(writer.wait_closed() for writer in writers), return_exceptions=True)
            finally:
                if task is not None:
                    self._connections.discard(task)

    def _allowed_request(self, header: bytes, *, inside_http_tunnel: bool = False) -> bytes | None:
        """只允许向固定源建隧道或发起同源 HTTP 请求。"""
        request_line, *fields = header.split(b"\r\n")
        method, target, protocol = request_line.split(b" ")
        if not _TOKEN.fullmatch(method) or protocol not in (b"HTTP/1.0", b"HTTP/1.1"):
            return None
        if method == b"CONNECT":
            if not inside_http_tunnel and target.lower() == self.origin.authority.encode("ascii"):
                return b""
            return None
        url = target.decode("ascii")
        if inside_http_tunnel:
            if not url.startswith("/") or url.startswith("//"):
                return None
            url = self.origin.url + url
        if self.origin.scheme != "http" or not self.origin.allows(url):
            return None
        parsed = parse_http_url(url)
        destination = parsed.path or "/"
        if parsed.query:
            destination = f"{destination}?{parsed.query}"
        retained = []
        for field in fields:
            name, _, _ = field.partition(b":")
            if not field:
                continue
            if not _TOKEN.fullmatch(name):
                return None
            if not name.lower().startswith(b"proxy-") and name.lower() not in {b"host", b"connection", b"upgrade"}:
                retained.append(field)
        return b"\r\n".join(
            [
                b" ".join((method, destination.encode("ascii"), protocol)),
                b"Host: " + self.origin.authority.encode("ascii"),
                b"Connection: close",
                *retained,
                b"",
                b"",
            ]
        )

    @staticmethod
    async def _open_tunnel(writer: asyncio.StreamWriter) -> None:
        """告知代理客户端可以开始协议握手或发送 HTTP 请求。"""
        writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await writer.drain()

    @staticmethod
    async def _reject(writer: asyncio.StreamWriter, status: bytes) -> None:
        """关闭不符合访问规则的连接。"""
        writer.write(b"HTTP/1.1 " + status + b"\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()

    @staticmethod
    async def _relay(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """有界传输已经验证的连接数据并处理双方提前断开。"""
        try:
            while data := await reader.read(_BUFFER_SIZE):
                writer.write(data)
                await writer.drain()
            if writer.can_write_eof():
                writer.write_eof()
        except OSError:
            writer.close()
