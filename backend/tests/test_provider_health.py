"""服务商检测与凭据轮换回归。"""

from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import SecretStr

from app.core.errors import ApplicationError
from app.services import provider_health
from app.services.model_catalog import read_catalog


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,code", [(401, "AUTH_DENIED"), (403, "FORBIDDEN"), (429, "RATE_LIMITED"), (503, "SERVER")]
)
async def test_catalog_failures(status: int, code: str) -> None:
    """不同故障不能误导用户更换密钥，也不能回显上游内容。"""
    transport = httpx.MockTransport(lambda _: httpx.Response(status, text="sensitive-body"))
    with pytest.raises(ApplicationError) as error:
        await read_catalog("https://example.org/models", "secret", transport)
    assert error.value.code == "MODEL_CATALOG_" + code
    assert "sensitive-body" not in str(error.value)


@pytest.mark.asyncio
async def test_preflight_rotation(monkeypatch: pytest.MonkeyPatch) -> None:
    """同址同密钥短期复用结果，轮换立即重新验证。"""
    probe = AsyncMock(side_effect=[ApplicationError("MODEL_CATALOG_AUTH_DENIED", "认证失败", 422), {"chat": {}}])
    monkeypatch.setattr(provider_health, "read_catalog", probe)
    monitor = provider_health.ProviderHealth()
    url = "https://example.org/v1"
    for _ in range(2):
        assert (await monitor.check(url, SecretStr("old"))).code == "MODEL_CATALOG_AUTH_DENIED"
    assert (await monitor.check(url, SecretStr("new"))).count == 1
    assert probe.await_count == 2


@pytest.mark.asyncio
async def test_preflight_only_rejects_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    """不支持目录或无目录权限时仍允许真实接口验证。"""
    probe = AsyncMock(side_effect=[
        ApplicationError("MODEL_CATALOG_FORBIDDEN", "权限不足", 422),
        ApplicationError("MODEL_CATALOG_AUTH_DENIED", "认证失败", 422),
        {"new-model": {}},
    ])
    monkeypatch.setattr(provider_health, "read_catalog", probe)
    monitor = provider_health.ProviderHealth()
    url = "https://example.org/v1"
    await monitor.preflight(url, SecretStr(""))
    await monitor.preflight(url, SecretStr("forbidden"))
    with pytest.raises(ApplicationError, match="认证失败"):
        await monitor.preflight(url, SecretStr("expired"))
    await monitor.check(url, SecretStr("expired"), source="enterprise:demo", age=0)
    assert monitor.snapshot()["enterprise:demo"].code == "OK"
    assert probe.await_count == 3


@pytest.mark.asyncio
async def test_daily_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    """相同密钥跨档案只检查一次，未满一天不重复请求。"""
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    service = MagicMock()
    service.capabilities = AsyncMock(return_value=SimpleNamespace(
        providers={"https://example.org/v1": "one"}, options=[],
    ))
    service.list_model_profiles = AsyncMock(return_value=[])
    service.provider_key = AsyncMock(return_value=SecretStr("demo"))
    embeddings = MagicMock()
    embeddings.view = AsyncMock(return_value=SimpleNamespace(profiles=[
        SimpleNamespace(id="two", url="https://example.org/v1", has_key=True, source="saved"),
    ]))
    embeddings.provider_key = AsyncMock(return_value=SecretStr("demo"))
    probe = AsyncMock(return_value={"a": {}})
    monkeypatch.setattr(provider_health, "read_catalog", probe)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock(side_effect=[None, asyncio.CancelledError()]))
    monitor = provider_health.ProviderHealth()
    with pytest.raises(asyncio.CancelledError):
        await monitor.monitor(service, embeddings)
    assert set(monitor.snapshot()) == {"one", "embedding:two"}
    probe.assert_awaited_once()


@pytest.mark.parametrize("status", [401, 403, 429, 502])
def test_inference_status(status: int) -> None:
    """上游鉴权异常不能触发工作台退出，也不暴露响应正文。"""
    req = httpx.Request("POST", "https://example.org")
    response = httpx.Response(status, request=req, text="secret")
    exc = provider_health.model_failure(httpx.HTTPStatusError("secret", request=req, response=response))
    assert str(status) in str(exc) and "secret" not in str(exc)
    assert exc.status_code != 401


@pytest.mark.asyncio
async def test_admin_probe_uses_saved_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """检测只使用服务端同址凭据，响应与历史记录不得包含密钥。"""
    from types import SimpleNamespace
    from uuid import uuid4

    from fastapi import FastAPI

    from app.api import admin, auth

    app = FastAPI()
    app.include_router(admin.router)
    app.dependency_overrides[auth.get_system_admin] = lambda: SimpleNamespace(user_id=uuid4())
    app.state.provider_health = provider_health.ProviderHealth()
    app.state.config_service = SimpleNamespace(provider_key=AsyncMock(return_value=SecretStr("test-credential")))
    catalog = AsyncMock(return_value={"vision": {}, "chat": {}})
    monkeypatch.setattr(provider_health, "read_catalog", catalog)
    route = "/api/admin/provider-key/health"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        result = await client.post(route, params={"credential_ref": "provider-key:test"},
                                   json={"url": "https://example.org/v1"})
        assert result.status_code == 200 and result.json()["count"] == 2
        report = await client.get(route)
        assert report.json()["provider-key:test"] == result.json()
        assert report.headers["cache-control"] == "no-store" and "test-credential" not in report.text
    catalog.assert_awaited_once_with("https://example.org/v1/models", "test-credential")


@pytest.mark.parametrize("status", [402, 429])
def test_quota_diagnosis(status: int) -> None:
    """额度用尽不应被误认为短期限流或凭据错误。"""
    response = httpx.Response(status, request=httpx.Request("POST", "https://example.org"),
                              json={"error": {"code": "insufficient_quota", "message": "sensitive"}})
    with pytest.raises(httpx.HTTPStatusError) as error:
        response.raise_for_status()
    result = provider_health.model_failure(error.value)
    assert result.code == "MODEL_QUOTA_EXHAUSTED"
    assert "sensitive" not in str(result)


def test_quota_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    """真实流式响应关闭前识别额度错误。"""
    from time import monotonic

    from app.services.image_understanding import request_image_text
    from app.services.model_discovery import MediaDraft

    transport = httpx.MockTransport(lambda _: httpx.Response(
        429, stream=httpx.ByteStream(b'{"error":{"code":"insufficient_quota"}}'),
    ))
    client = httpx.Client(transport=transport)
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client)
    model = MediaDraft(kind="多模态", model="vl", url="https://example.org/v1")
    with pytest.raises(ApplicationError) as failure:
        request_image_text(b"test", "test", model, monotonic() + 10)
    assert failure.value.code == "MODEL_QUOTA_EXHAUSTED"
