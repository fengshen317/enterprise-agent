"""隔离 BrowserSkill 的服务进程及 MCP 内容块，不向模型暴露通用工具。"""

import asyncio
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any
from uuid import UUID

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent

from app.core.config import Settings
from app.core.errors import ApplicationError

ENDPOINT = "/api/browser/bsk/extension"
CLI_TIMEOUT = 8
STEP_TIMEOUT = 35
BORROW_SECONDS = 30


def environment(settings: Settings) -> dict[str, str]:
    """仅传递子进程的必要变量，避免继承 API、数据库和其他 Agent 的凭据。"""
    env = {k: os.environ[k] for k in ("PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "TEMP", "TMP") if k in os.environ}
    return dict(env, BSK_HOME=str(settings.browserskill_home.resolve()), BSK_AUTO_START="0", BSK_AUTO_UPDATE="off")


def unavailable() -> ApplicationError:
    """错误不回显包含配对链接、站点信息的诊断文本。"""
    return ApplicationError("BSK_UNAVAILABLE", "BrowserSkill 连接中断，请检查扩展和设备配对状态。", 503)


async def command(settings: Settings, *args: str) -> str:
    """仅供固定的设备管理指令调用。"""
    if not settings.browserskill_enabled or not settings.browser_pilot_enabled:
        raise ApplicationError("BSK_DISABLED", "未启用 BrowserSkill。", 404)
    try:
        proc = await asyncio.create_subprocess_exec(
            settings.browserskill_cli, "daemon", *args, env=environment(settings),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), CLI_TIMEOUT)
        finally:
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
        if proc.returncode:
            raise unavailable()
        return stdout.decode().strip()
    except (OSError, UnicodeError, TimeoutError):
        raise unavailable() from None


@asynccontextmanager
async def daemon(settings: Settings) -> AsyncIterator[None]:
    """单 Worker 持有私有回环服务，公网只通过经过身份绑定的 API 网关接入。"""
    if not settings.browserskill_enabled or not settings.browser_pilot_enabled:
        yield
        return
    base = settings.public_app_base_url.rstrip("/")
    if settings.environment == "production" and not base.startswith("https://"):
        raise RuntimeError("生产 BrowserSkill 需要 HTTPS 工作台地址")
    url = base.replace("https://", "wss://", 1).replace("http://", "ws://", 1) + ENDPOINT
    settings.browserskill_home.mkdir(mode=0o700, parents=True, exist_ok=True)
    proc = await asyncio.create_subprocess_exec(
        settings.browserskill_cli, "daemon", "start", "--mode", "server", "--listen", "127.0.0.1",
        "--port", str(settings.browserskill_port), "--public-url", url, "--session-idle", "5m",
        env=environment(settings), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        for _ in range(80):
            await asyncio.sleep(0.1)
            if proc.returncode is not None:
                raise RuntimeError("BrowserSkill 启动失败，请检查回环端口、工作台地址与数据目录")
            try:
                _, writer = await asyncio.open_connection("127.0.0.1", settings.browserskill_port)
            except OSError:
                continue
            writer.close()
            await writer.wait_closed()
            break
        else:
            raise unavailable()
        yield
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.terminate()
            await proc.wait()


@asynccontextmanager
async def connect(settings: Settings, workflow: UUID, *, initial: bool = False) -> AsyncIterator[ClientSession]:
    """按工作流固定作用域，否则 stdio 断开会回收尚需续问的标签页。"""
    env = dict(environment(settings), BSK_SCOPE=f"sequence-{workflow.hex}")
    params = StdioServerParameters(command=settings.browserskill_cli, args=["mcp"], env=env)
    try:
        timeout = STEP_TIMEOUT + (BORROW_SECONDS if initial else 0)
        async with asyncio.timeout(timeout), stdio_client(params) as streams, ClientSession(*streams) as session:
            await session.initialize()
            yield session
    except ExceptionGroup as errors:
        # MCP 的多层任务组会包装业务异常，保留可向用户展示的失败原因。
        error: BaseException = errors
        while isinstance(error, BaseExceptionGroup):
            error = error.exceptions[0]
        if isinstance(error, ApplicationError):
            raise error from None
        raise unavailable() from None
    except (TimeoutError, OSError):
        raise unavailable() from None


async def invoke(client: ClientSession, tool: str, action: str, **args: Any) -> tuple[dict[str, Any], str]:
    """分开解析 JSON 回执和可见页面，拒绝透传脚本、文件以及调试动作。"""
    if tool == "tabs":
        # 只向服务端匹配器开放三个固定命令，禁止关闭、切换和覆盖扩展的确认设置。
        valid = (
            (action == "list" and set(args) == {"session", "scope"} and args["scope"] == "user")
            or (type(args.get("tab_id")) is int and (
                (action == "borrow" and set(args) == {"session", "tab_id", "confirmation_timeout_ms"}
                 and args["confirmation_timeout_ms"] == BORROW_SECONDS * 1000)
                or (action == "return" and set(args) == {"session", "tab_id"})
            ))
        )
        if not valid or not args.get("session"):
            raise ApplicationError("BSK_FORBIDDEN", "未授权的标签页操作。", 403)
    elif (tool, action) == ("interact", "press"):
        params = args.get("params", {})
        if params.get("key") != "Enter" or set(params) != {"key", "ref"} or not params["ref"].startswith("@e"):
            raise ApplicationError("BSK_FORBIDDEN", "仅允许在经过验证的分页或日期范围输入框确认。", 403)
    elif (tool, action) not in {
        ("session", "start"), ("session", "stop"), ("session", "sync"), ("page", "navigate"),
        ("inspect", "extract"), ("interact", "click"), ("interact", "fill"), ("interact", "select"),
    }:
        raise ApplicationError("BSK_FORBIDDEN", "未授权的浏览器操作", 403)
    reply = await client.call_tool("bsk_" + tool, {"action": action, **args})
    blocks = reply.content
    if reply.isError or not blocks or not isinstance(blocks[0], TextContent):
        raise ApplicationError("BSK_ACTION_FAILED", "浏览器未确认操作结果，请核对页面，勿重复操作。", 409)
    data = json.loads(blocks[0].text)
    if not isinstance(data, dict):
        raise unavailable()
    text = blocks[1].text if len(blocks) > 1 and isinstance(blocks[1], TextContent) else ""
    return data, text
