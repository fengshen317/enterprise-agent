"""管理员后台网关：工作台会话鉴权、独立源和 RAGFlow 原生登录交接。"""

import asyncio
import json
import secrets
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, StreamingResponse

from app.api.auth import SystemAdminDependency, auth_service
from app.core.config import MANAGED_RAGFLOW_URL, Settings
from app.core.errors import ApplicationError
from app.core.security import COOKIE_NAME

router = APIRouter(prefix="/api/admin/ragflow", tags=["RAGFlow 后台"])
PROXY_PREFIX = b"/api/admin/ragflow/proxy"
BRIDGE_COOKIE = "ea_ragflow_session"
HOP_HEADERS = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
               "transfer-encoding", "upgrade"}


def portal_origin(settings: Settings) -> str:
    """只允许同主机的独立源，以共享 HttpOnly 会话并隔离原生后台脚本。"""
    value = settings.ragflow_admin_public_url.rstrip("/")
    try:
        portal = urlsplit(value)
        app = urlsplit(settings.public_app_base_url)
        same_port = (portal.port or (443 if portal.scheme == "https" else 80)) == (
            app.port or (443 if app.scheme == "https" else 80)
        )
    except ValueError as exc:
        raise ApplicationError("RAGFLOW_ADMIN_NOT_CONFIGURED", "RAGFlow 远程后台地址不正确", 503) from exc
    if (portal.scheme not in ("http", "https") or portal.scheme != app.scheme
            or not portal.hostname or portal.hostname != app.hostname
            or portal.username or portal.password or portal.path or portal.query or portal.fragment
            or same_port
            or (settings.environment == "production" and portal.scheme != "https")
            or settings.ragflow_base_url.rstrip("/") != MANAGED_RAGFLOW_URL):
        raise ApplicationError("RAGFLOW_ADMIN_NOT_CONFIGURED", "RAGFlow 远程后台入口尚未配置", 503)
    return value


def bridge_cookie(settings: Settings) -> str:
    """生产环境禁止其他路径或子域覆盖后台会话 Cookie。"""
    secure = settings.auth_cookie_secure or settings.environment == "production"
    return "__Host-" + BRIDGE_COOKIE if secure else BRIDGE_COOKIE


@router.post("/open")
async def open_admin(request: Request, response: Response, identity: SystemAdminDependency) -> dict[str, str]:
    """使用现有 CSRF 校验签发跨端口导航所需的 HttpOnly 会话副本。"""
    settings = request.app.state.settings
    origin = portal_origin(settings)
    response.set_cookie(
        bridge_cookie(settings), request.cookies[COOKIE_NAME], path="/", httponly=True, samesite="strict",
        secure=settings.auth_cookie_secure or settings.environment == "production",
        max_age=max(1, int((identity.expires_at - datetime.now(UTC)).total_seconds())),
    )
    response.headers["Cache-Control"] = "no-store"
    return {"url": origin + "/ea-sso"}


async def authorize_proxy(request: Request) -> str:
    """每次请求重新验证工作台权限，禁止从工作台源承载原生后台脚本。"""
    settings = request.app.state.settings
    origin = portal_origin(settings)
    if request.headers.get("host", "").lower() != urlsplit(origin).netloc.lower():
        raise ApplicationError("RAGFLOW_ADMIN_ORIGIN_REQUIRED", "请从工作台的 RAGFlow 后台入口访问", 403)
    identity = await auth_service(request).authenticate(request.cookies.get(bridge_cookie(settings), ""))
    if identity.must_change_password or not auth_service(request).is_system_admin(identity):
        raise ApplicationError("SYSTEM_ADMIN_REQUIRED", "只有系统管理员可以进入 RAGFlow 后台", 403)
    # 原生前端不认识工作台 CSRF 请求头；独立源的写请求必须携带自身 Origin。
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("origin") != origin:
        raise ApplicationError("ORIGIN_NOT_TRUSTED", "请求来源不受信任", 403)
    return origin


async def sso_page(settings: Settings) -> HTMLResponse:
    """在后台源交接原生会话；密码只在服务器文件与容器内网中流转。"""
    try:
        credentials = json.loads(await asyncio.to_thread(settings.ragflow_admin_login_file.read_text, encoding="utf-8"))
        if (not isinstance(credentials, dict) or not isinstance(credentials.get("email"), str)
                or not isinstance(credentials.get("password"), str)):
            raise ValueError("invalid credential file")
        async with httpx.AsyncClient(timeout=15, trust_env=False, follow_redirects=False) as client:
            result = await client.post(MANAGED_RAGFLOW_URL + "/api/v1/admin/login", json=credentials)
        payload = result.json()
        data = payload.get("data")
        authorization = result.headers.get("authorization")
        if (result.is_error or payload.get("code") != 0 or not authorization or not isinstance(data, dict)
                or not isinstance(data.get("access_token"), str)):
            raise ValueError("invalid login response")
    except (OSError, ValueError, AttributeError, httpx.HTTPError) as exc:
        raise ApplicationError(
            "RAGFLOW_ADMIN_LOGIN_FAILED", "后台自动登录失败，请检查管理员凭据并重新运行 RAGFlow 初始化", 502,
        ) from exc
    nonce = secrets.token_urlsafe(24)
    user = {**data, "name": data.get("nickname", "管理员")}
    values = {"AdminAuthorization": authorization, "AdminToken": data["access_token"],
              "AdminUserInfo": json.dumps(user, ensure_ascii=False)}
    # 防止上游昵称等字段结束 script 标签；会话只写入独立源的原生存储键。
    encoded = json.dumps(values, ensure_ascii=True).replace("<", "\\u003c")
    html = ("<!doctype html><html lang=zh><meta charset=utf-8><title>进入 RAGFlow</title>"
            f'<script nonce="{nonce}">for(const [k,v] of Object.entries({encoded}))'
            '{localStorage.setItem(k,v)}location.replace("/admin/services");</script>'
            "<p>正在进入 RAGFlow 管理后台…</p></html>")
    return HTMLResponse(html, headers={
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
        "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{nonce}'; frame-ancestors 'none'",
    })


def forwarded_headers(headers: httpx.Headers) -> dict[str, str]:
    """过滤逐跳头和 Cookie，避免工作台凭据传给上游或被上游覆盖。"""
    connection = {part.strip().lower() for part in headers.get("connection", "").split(",")}
    blocked = HOP_HEADERS | connection | {"host", "cookie", "set-cookie", "content-length"}
    return {key: value for key, value in headers.items()
            if key.lower() not in blocked and not key.lower().startswith("x-forwarded-")}


@router.api_route("/proxy/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
async def proxy_admin(request: Request, path: str) -> Response:
    """固定转发内置 RAGFlow，静态资源和 API 均经过管理员会话校验。"""
    origin = await authorize_proxy(request)
    if path == "ea-sso" and request.method == "GET":
        return await sso_page(request.app.state.settings)
    raw = request.scope.get("raw_path", request.url.path.encode()).split(b"?", 1)[0]
    raw_path = raw[len(PROXY_PREFIX):]
    query = request.scope["query_string"]
    url = httpx.URL(MANAGED_RAGFLOW_URL).copy_with(raw_path=raw_path + (b"?" + query if query else b""))
    headers = forwarded_headers(httpx.Headers(request.headers))
    # 压缩由公网入口处理，避免转发响应体时与上游长度或编码不一致。
    headers["accept-encoding"] = "identity"
    client = httpx.AsyncClient(timeout=httpx.Timeout(60, read=120, connect=10), trust_env=False,
                               follow_redirects=False)
    body = bytearray()
    try:
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 64 * 1024 * 1024:
                raise ApplicationError("FILE_TOO_LARGE", "后台请求不能超过 64 MiB", 413)
        upstream = await client.send(client.build_request(request.method, url, headers=headers, content=bytes(body)),
                                     stream=True)
    except BaseException as exc:
        await client.aclose()
        if isinstance(exc, httpx.HTTPError):
            raise ApplicationError("RAGFLOW_UNAVAILABLE", "RAGFlow 后台暂时无法连接", 502) from exc
        raise
    output_headers = forwarded_headers(upstream.headers)
    output_headers.update({"cache-control": "no-store", "vary": "Cookie", "x-frame-options": "DENY"})
    location = output_headers.get("location", "")
    if location.startswith(MANAGED_RAGFLOW_URL + "/"):
        output_headers["location"] = origin + location[len(MANAGED_RAGFLOW_URL):]

    async def stream() -> AsyncIterator[bytes]:
        """浏览器断开或流完成时都释放连接，不共享不同管理员的 Cookie 容器。"""
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(stream(), status_code=upstream.status_code, headers=output_headers)
