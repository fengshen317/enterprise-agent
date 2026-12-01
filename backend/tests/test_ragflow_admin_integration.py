"""真实数据库会话验证后台网关，受控 RAGFlow 仅用于协议回归。"""

import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from app.api.ragflow_admin import BRIDGE_COOKIE, PROXY_PREFIX, portal_origin
from app.core.config import Settings
from app.core.errors import ApplicationError
from tests.auth_helpers import TEST_PASSWORD
from tests.test_chat_integration import ControlledProvider
from tests.test_chat_integration import chat as chat

pytestmark = pytest.mark.integration
NATIVE = "http://test:9443"


@pytest.mark.parametrize("isolated_tab", [False, True])
async def test_admin_gate_origin_csrf_and_logout(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider], isolated_tab: bool,
) -> None:
    """普通空间管理员不可进入，系统管理员仍须满足 CSRF、独立源和会话有效性。"""
    app, client, _ = chat
    app.state.settings.ragflow_base_url = "http://ragflow:80"
    app.state.settings.public_app_base_url = "http://test"
    app.state.settings.ragflow_admin_public_url = NATIVE
    assert (await client.post("/api/admin/ragflow/open")).status_code == 403
    app.state.settings.system_admin_username = (await client.get("/api/auth/me")).json()["user"]["username"]
    if isolated_tab:
        client.headers["X-Session-Slot"] = uuid4().hex
        signed_in = await client.post("/api/auth/login", json={
            "username": app.state.settings.system_admin_username, "password": TEST_PASSWORD,
        })
        assert signed_in.status_code == 200
        client.headers["X-CSRF-Token"] = signed_in.json()["csrf_token"]
    csrf = client.headers.pop("X-CSRF-Token")
    assert (await client.post("/api/admin/ragflow/open")).status_code == 403
    client.headers["X-CSRF-Token"] = csrf
    opened = await client.post("/api/admin/ragflow/open")
    assert opened.status_code == 200 and opened.json() == {"url": NATIVE + "/ea-sso"}
    assert "HttpOnly" in opened.headers["set-cookie"] and "SameSite=strict" in opened.headers["set-cookie"]
    assert "Path=/" in opened.headers["set-cookie"] and opened.headers["cache-control"] == "no-store"
    token = client.cookies.get(BRIDGE_COOKIE)
    assert token and token not in opened.text
    path = PROXY_PREFIX.decode() + "/admin"
    assert (await client.get(path)).status_code == 403
    # 即使同站的工作台页面发起请求，也不能跨源写入原生后台。
    assert (await client.post(NATIVE + path)).status_code == 403
    app.state.settings.system_admin_username = "someone_else"
    assert (await client.get(NATIVE + path)).status_code == 403
    app.state.settings.system_admin_username = (await client.get("/api/auth/me")).json()["user"]["username"]
    assert (await client.post("/api/auth/logout")).status_code == 204
    revoked = await client.get(NATIVE + path, headers={"Cookie": f"{BRIDGE_COOKIE}={token}"})
    assert revoked.status_code == 401


async def test_native_sso_assets_and_encoded_api_paths(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider], monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """交接原生存储键，过滤 Cookie 并保留模型标识里的转义斜线与查询参数。"""
    app, client, _ = chat
    settings = app.state.settings
    settings.ragflow_base_url = "http://ragflow:80"
    settings.public_app_base_url = "http://test"
    settings.ragflow_admin_public_url = NATIVE
    settings.ragflow_admin_login_file = tmp_path / "login.json"
    settings.ragflow_admin_login_file.write_text(json.dumps({"email": "admin@ragflow.io", "password": "encrypted"}))
    settings.system_admin_username = (await client.get("/api/auth/me")).json()["user"]["username"]
    await client.post("/api/admin/ragflow/open")
    seen: list[httpx.Request] = []

    async def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/login"):
            return httpx.Response(200, headers={"Authorization": "native-authorization"}, json={
                "code": 0, "data": {"access_token": "native-token", "nickname": "</script><script>bad()"},
            })
        assert "cookie" not in request.headers and "x-forwarded-host" not in request.headers
        assert request.headers["authorization"] == "native-authorization"
        return httpx.Response(200, headers={"set-cookie": "ea_session=evil; Path=/api", "content-type": "text/plain"},
                              stream=httpx.ByteStream(b"native-response"))

    factory = httpx.AsyncClient
    monkeypatch.setattr("app.api.ragflow_admin.httpx.AsyncClient",
                        lambda **kwargs: factory(**kwargs, transport=httpx.MockTransport(upstream)))
    prefix = NATIVE + PROXY_PREFIX.decode()
    bootstrap = await client.get(prefix + "/ea-sso")
    assert bootstrap.status_code == 200
    assert all(key in bootstrap.text for key in ("AdminAuthorization", "AdminToken", "AdminUserInfo"))
    assert "encrypted" not in bootstrap.text and "</script><script>bad()" not in bootstrap.text
    assert 'location.replace("/admin/services")' in bootstrap.text
    assert "nonce-" in bootstrap.headers["content-security-policy"]
    assert bootstrap.headers["cache-control"] == "no-store"
    result = await client.put(prefix + "/api/v1/admin/models/Qwen%2FModel?q=a%2Fb", content=b"payload",
                              headers={"Origin": NATIVE, "Authorization": "native-authorization",
                                       "X-Forwarded-Host": "evil"})
    assert result.status_code == 200 and result.content == b"native-response"
    assert seen[-1].url.raw_path == b"/api/v1/admin/models/Qwen%2FModel?q=a%2Fb"
    assert seen[-1].content == b"payload" and seen[-1].url.host == "ragflow"
    assert "set-cookie" not in result.headers and result.headers["cache-control"] == "no-store"
    settings.ragflow_admin_login_file.unlink()
    failed = await client.get(prefix + "/ea-sso")
    assert failed.status_code == 502 and "encrypted" not in failed.text


@pytest.mark.parametrize("portal", [
    "http://test", "http://test:80", "https://evil:8443", "http://test:9443/path", "http://x@test:9443",
    "http://test:99999",
])
def test_reject_unsafe_native_origins(portal: str) -> None:
    """后台必须是同主机的独立源，不能承载于工作台自身或外部网站。"""
    settings = Settings(_env_file=None, environment="test", public_app_base_url="http://test",
                        ragflow_base_url="http://ragflow:80", ragflow_admin_public_url=portal)
    with pytest.raises(ApplicationError):
        portal_origin(settings)
