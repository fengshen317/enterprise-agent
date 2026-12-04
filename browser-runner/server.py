"""提供仅由后端调用的云浏览器 HTTP API。"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any, cast
from uuid import UUID

import uvicorn
from playwright.async_api import async_playwright
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from egress import OriginProxy
from sessions import RunnerError, Session, Sessions, Settings

_MAX_REQUEST_BYTES = 256 * 1024
_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


class VerifyCaller(BaseHTTPMiddleware):
    """校验私有调用令牌并过滤原始错误，避免记录请求正文或凭据。"""

    def __init__(self, app: Any, token: str) -> None:
        """保存固定调用令牌，不提供公开的调试入口。"""
        super().__init__(app)
        self.expected = f"Bearer {token}".encode("ascii")

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        """只有持有后端令牌的请求才能访问会话。"""
        header = request.headers.get("authorization", "").encode("latin-1")
        if not hmac.compare_digest(header, self.expected):
            return _error_response("unauthorized", "缺少有效的浏览器运行器授权", 401)
        try:
            response = await call_next(request)
        except RunnerError as error:
            return _error_response(error.code, error.detail, error.status)
        except ClientDisconnect:
            return _error_response("client_disconnected", "调用者已断开", 400)
        except Exception:
            return _error_response("runner_error", "浏览器运行器暂时无法处理请求", 500)
        response.headers.update(_HEADERS)
        return response


def _error_response(code: str, detail: str, status: int) -> JSONResponse:
    """返回固定结构，并防止浏览器画面、状态或错误被缓存。"""
    return JSONResponse({"code": code, "detail": detail}, status_code=status, headers=_HEADERS)


def _session_manager(request: Request) -> Sessions:
    """从应用生命周期上下文获取会话管理器。"""
    return cast(Sessions, request.app.state.sessions)


def _session_id(value: object) -> UUID:
    """校验会话 ID，拒绝任意路径或命令字符串。"""
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        try:
            identifier = UUID(value)
            if str(identifier) == value.lower():
                return identifier
        except ValueError:
            pass
    raise RunnerError("invalid_session_id", "会话标识必须为 UUID", 422)


async def _payload(request: Request) -> dict[str, Any]:
    """限制请求体尺寸，只解析 JSON 对象且不回显任何字段值。"""
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > _MAX_REQUEST_BYTES:
            raise RunnerError("request_too_large", "浏览器请求超出允许大小", 413)
        data.extend(chunk)
    try:
        payload = json.loads(data)
    except (ValueError, RecursionError):
        raise RunnerError("invalid_json", "浏览器请求需要有效的 JSON 对象", 422) from None
    if not isinstance(payload, dict):
        raise RunnerError("invalid_json", "浏览器请求需要有效的 JSON 对象", 422)
    return payload


async def create_session(request: Request) -> JSONResponse:
    """启动新浏览器进程并进入配置的试点页面。"""
    payload = await _payload(request)
    url = payload.get("url")
    if not isinstance(url, str) or len(url) > _MAX_REQUEST_BYTES:
        raise RunnerError("invalid_url", "需要有效的试点页面地址", 422)
    result = await _session_manager(request).create(_session_id(payload.get("id")), url, payload.get("storage_state"))
    return JSONResponse(result)


async def get_frame(request: Request) -> Response:
    """返回当前页面的 JPEG 画面。"""
    result, waiting_for_login = await _session_manager(request).use(
        _session_id(request.path_params["id"]), Session.frame,
    )
    return Response(result, media_type="image/jpeg",
                    headers={"X-Sequence-Browser-Login": "waiting" if waiting_for_login else "changed"})


async def input_action(request: Request) -> JSONResponse:
    """将一次明确的接管输入转交给浏览器。"""
    payload = await _payload(request)
    result = await _session_manager(request).use(
        _session_id(request.path_params["id"]),
        lambda session: session.input(payload),
    )
    return JSONResponse(result)


async def read_columns(request: Request) -> JSONResponse:
    """按请求顺序读取指定的可见表格列。"""
    payload = await _payload(request)
    result = await _session_manager(request).use(
        _session_id(request.path_params["id"]),
        lambda session: session.read(payload.get("columns")),
    )
    return JSONResponse(result)


async def read_overview(request: Request) -> JSONResponse:
    """读取当前任务页面的可见文字与表头。"""
    result = await _session_manager(request).use(_session_id(request.path_params["id"]), Session.overview)
    return JSONResponse(result)


async def check_ready(request: Request) -> JSONResponse:
    """检查用户接管的会话是否已经可以恢复原任务。"""
    payload = await _payload(request) if request.headers.get("content-type") else {}
    result = await _session_manager(request).use(
        _session_id(request.path_params["id"]), lambda session: session.ready(initial=payload.get("initial", True)),
    )
    return JSONResponse(result)


async def workflow_step(request: Request) -> JSONResponse:
    """一次只执行一个已经核对站点的只读网页步骤。"""
    payload = await _payload(request)
    result = await _session_manager(request).use(
        _session_id(request.path_params["id"]), lambda session: session.workflow(payload),
    )
    return JSONResponse(result)


async def preview_form(request: Request) -> JSONResponse:
    """验证目标页面的表单字段并返回预览。"""
    payload = await _payload(request)
    result = await _session_manager(request).use(
        _session_id(request.path_params["id"]),
        lambda session: session.preview(payload.get("fields")),
    )
    return JSONResponse(result)


async def get_state(request: Request) -> JSONResponse:
    """导出当前会话的同源登录状态供后端加密保存。"""
    result = await _session_manager(request).use(_session_id(request.path_params["id"]), Session.state)
    return JSONResponse(result)


async def delete_session(request: Request) -> Response:
    """关闭浏览器及其独立进程。"""
    await _session_manager(request).close(_session_id(request.path_params["id"]))
    return Response(status_code=204)


def create_app(settings: Settings | None = None) -> Starlette:
    """构造单进程运行器并管理 Chromium 驱动及代理的生命周期。"""
    config = settings or Settings.from_environment()

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        """先启动出站代理，再启动回收任务并在退出时关闭全部浏览器。"""
        async with OriginProxy(config.origin) as proxy, async_playwright() as driver:
            manager = Sessions(config, driver.chromium, proxy.url)
            app.state.sessions = manager
            reaper = asyncio.create_task(manager.expire_idle())
            try:
                yield
            finally:
                reaper.cancel()
                with suppress(asyncio.CancelledError):
                    await reaper
                await manager.close_all()

    return Starlette(
        debug=False,
        lifespan=lifespan,
        middleware=[Middleware(VerifyCaller, token=config.token)],
        routes=[
            Route("/sessions", create_session, methods=["POST"]),
            Route("/sessions/{id:uuid}/frame", get_frame, methods=["GET"]),
            Route("/sessions/{id:uuid}/input", input_action, methods=["POST"]),
            Route("/sessions/{id:uuid}/read", read_columns, methods=["POST"]),
            Route("/sessions/{id:uuid}/overview", read_overview, methods=["POST"]),
            Route("/sessions/{id:uuid}/ready", check_ready, methods=["POST"]),
            Route("/sessions/{id:uuid}/workflow", workflow_step, methods=["POST"]),
            Route("/sessions/{id:uuid}/preview", preview_form, methods=["POST"]),
            Route("/sessions/{id:uuid}/state", get_state, methods=["GET"]),
            Route("/sessions/{id:uuid}", delete_session, methods=["DELETE"]),
        ],
    )


if __name__ == "__main__":
    # Playwright 的调试日志会包含浏览器指令，运行器启动时关闭此类输出。
    os.environ.pop("DEBUG", None)
    os.environ.pop("PWDEBUG", None)
    uvicorn.run(
        create_app,
        factory=True,
        host=os.environ.get("BROWSER_BIND_HOST", "127.0.0.1"),
        port=int(os.environ.get("BROWSER_PORT", "8080")),
        workers=1,
        access_log=False,
        proxy_headers=False,
        server_header=False,
        limit_concurrency=64,
        timeout_keep_alive=5,
    )
