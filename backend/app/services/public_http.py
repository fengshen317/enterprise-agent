"""公开资料的有界 HTTPS 读取；每跳固定公网 IP，同时保留域名证书校验。"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urljoin

import httpx

from app.core.errors import ApplicationError

MAX_SOURCE_BYTES = 2 * 1024 * 1024
SOURCE_TIMEOUT = 15
GITHUB_HOSTS = frozenset({"github.com", "api.github.com", "raw.githubusercontent.com"})
FAKE_IP_RANGE = ipaddress.IPv4Network("198.18.0.0/15")
FAKE_IPV6_RANGE = ipaddress.IPv6Network("2001:2::/48")


def public_url(value: str) -> httpx.URL:
    """校验无需认证的 HTTPS 地址，不接受自定义端口或 URL 凭据。

    Args:
        value: 模型提供或上游重定向返回的 URL。

    Returns:
        去除片段的标准 URL。
    """
    try:
        url = httpx.URL(value)
        if url.scheme != "https" or not url.host or url.port not in (None, 443) or url.userinfo:
            raise ValueError
        return url.copy_with(fragment=None)
    except (ValueError, httpx.InvalidURL) as exc:
        raise ApplicationError("SOURCE_INVALID_URL", "请提供不含账号密码的公开 HTTPS 地址，端口为 443") from exc


def _global_ip(value: str) -> bool:
    """拒绝回环、私网、映射私网、保留网段和多播地址。"""
    address = ipaddress.ip_address(value)
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address.is_global and not address.is_multicast


def _fake_ip(value: str) -> bool:
    """仅识别代理使用的基准测试地址段，不把其他内网地址视为可恢复。"""
    address = ipaddress.ip_address(value)
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return (
        address in FAKE_IP_RANGE if isinstance(address, ipaddress.IPv4Address)
        else address in FAKE_IPV6_RANGE
    )


async def _public_dns_ip(host: str) -> str:
    """通过固定 HTTPS 公共 DNS 复核，连接仍只允许验证后的公网地址。"""
    async with httpx.AsyncClient(timeout=5, trust_env=False, follow_redirects=False) as client:
        response = await client.get("https://8.8.8.8/resolve", params={"name": host, "type": "A"})
        response.raise_for_status()
        try:
            body = response.json()
            ips = [str(item["data"]) for item in body.get("Answer", []) if item.get("type") == 1]
            if body.get("Status") != 0 or body.get("TC") or not ips or not all(_global_ip(ip) for ip in ips):
                raise ValueError
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise ApplicationError("SOURCE_DNS_ERROR", "公网 DNS 复核失败，请检查部署网络", 502) from exc
        return ips[0]


async def public_ip(host: str) -> str:
    """校验整组 DNS 应答，防止混合地址和检查后再次解析导致内网访问。

    Args:
        host: 当前一跳的真实目标域名。

    Returns:
        本次连接必须使用的公网地址。
    """
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if not _global_ip(str(literal)):
            raise ApplicationError("SOURCE_NON_PUBLIC", "资料地址指向非公网 IP，已拒绝访问")
        return str(literal)
    try:
        records = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        ips = list(dict.fromkeys(str(record[4][0]) for record in records))
    except OSError as exc:
        if host in GITHUB_HOSTS:
            return await _public_dns_ip(host)
        raise ApplicationError("SOURCE_DNS_ERROR", "资料域名解析失败，请检查部署 DNS", 502) from exc
    if not ips or not all(_global_ip(ip) for ip in ips):
        # Fake-IP 复核只使用公开 DNS 的结果；真实内网应答与混合私网应答仍拒绝。
        fake_only = bool(ips) and all(_global_ip(ip) or _fake_ip(ip) for ip in ips)
        if host in GITHUB_HOSTS or fake_only:
            return await _public_dns_ip(host)
        raise ApplicationError("SOURCE_NON_PUBLIC", "资料域名包含非公网 IP，请检查 DNS 或代理的 Fake-IP 设置")
    return ips[0]


@dataclass(frozen=True)
class PublicResponse:
    """保留实际来源与有界正文，不向调用者开放任意请求头。"""

    url: str
    content_type: str
    content: bytes
    encoding: str


async def fetch_public(url: str, *, github_api: bool = False) -> PublicResponse:
    """读取公开文本资源，每次重定向重新执行 URL、DNS 和 TLS 校验。

    Args:
        url: 公开 HTTPS 地址。
        github_api: 为 GitHub REST 设置固定 Accept，并限制所有跳转目标。

    Returns:
        不超过 2 MiB 的解压后响应。

    Raises:
        ApplicationError: 网络、响应大小、重定向或上游访问限制导致读取失败。
    """
    current = public_url(url)
    try:
        async with (
            asyncio.timeout(SOURCE_TIMEOUT),
            httpx.AsyncClient(
                timeout=SOURCE_TIMEOUT, trust_env=False, follow_redirects=False,
                # 同 IP 的不同域名需要分别握手，避免复用连接跳过新域名的证书检查。
                limits=httpx.Limits(max_keepalive_connections=0),
            ) as client,
        ):
            for _ in range(5):
                if github_api and current.host != "api.github.com":
                    raise ApplicationError("SOURCE_INVALID_URL", "GitHub API 重定向到了非 API 域名")
                ip = await public_ip(current.host)
                headers = {"Host": current.host, "User-Agent": "EnterpriseAgent-Sources/1.0"}
                if github_api:
                    headers["Accept"] = "application/vnd.github+json"
                async with client.stream(
                    "GET", current.copy_with(host=ip), headers=headers,
                    extensions={"sni_hostname": current.host},
                ) as response:
                    if response.is_redirect:
                        location = response.headers.get("location")
                        if not location:
                            raise ApplicationError("SOURCE_INVALID_RESPONSE", "资料重定向缺少地址", 502)
                        current = public_url(urljoin(str(current), location))
                        continue
                    if response.status_code == 404:
                        raise ApplicationError(
                            "SOURCE_NOT_FOUND", "公开资料不存在或需要登录；请核对仓库、版本与路径", 404,
                        )
                    if response.status_code in {403, 429}:
                        raise ApplicationError("SOURCE_ACCESS_LIMITED", "来源限制访问或请求额度已用尽，请稍后重试", 502)
                    response.raise_for_status()
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(data) + len(chunk) > MAX_SOURCE_BYTES:
                            raise ApplicationError("SOURCE_TOO_LARGE", "资料响应超过 2 MiB，请选择具体文件或较小页面")
                        data.extend(chunk)
                    return PublicResponse(
                        str(current), response.headers.get("content-type", "").split(";", 1)[0].lower().strip(),
                        bytes(data), response.encoding or "utf-8",
                    )
        raise ApplicationError("SOURCE_REDIRECT_LIMIT", "资料重定向过多，请提供最终公开地址", 502)
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise ApplicationError("SOURCE_TIMEOUT", "公开资料读取超时，请稍后重试", 504) from exc
    except httpx.HTTPError as exc:
        raise ApplicationError("SOURCE_NETWORK_ERROR", "公开资料请求失败，请检查部署出站网络或来源可用性", 502) from exc
