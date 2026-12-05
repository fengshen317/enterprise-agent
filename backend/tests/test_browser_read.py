"""测试浏览器试点的输入与模型输出边界。"""

from uuid import uuid4

import httpx
import pytest
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.capabilities.builtins.browser import browser_read_spec
from app.capabilities.registry import build_default_registry
from app.core.config import Settings
from app.core.errors import ApplicationError
from app.schemas.browser import BrowserCloudStart, BrowserInput, BrowserSnapshot, page_origin, page_url
from app.services.browser_read import BrowserReadService


def test_browser_target_origin_and_source_redaction() -> None:
    """比较完整来源并移除查询和片段，拒绝含账号的页面地址。"""
    assert page_origin("https://erp.example:443/orders") == page_origin("https://erp.example")
    assert page_origin("https://erp.example:444/orders") != page_origin("https://erp.example")
    assert page_url("https://erp.example/orders?code=secret#fragment", redact=True) == "https://erp.example/orders"
    with pytest.raises(ApplicationError):
        page_url("https://erp.example@other.example/orders")
    with pytest.raises(ApplicationError):
        page_url("https://erp.example\\other.example/orders")


def test_browser_snapshot_requires_exact_columns() -> None:
    """重复字段、错位行和超出总预算的输入被拒绝。"""
    base = {"url": "https://erp.example/orders", "title": "订单"}
    with pytest.raises(ValidationError):
        BrowserSnapshot.model_validate({**base, "columns": ["名称", "名称"], "rows": []})
    with pytest.raises(ValidationError):
        BrowserSnapshot.model_validate({**base, "columns": ["名称"], "rows": [["A", "多一列"]]})
    with pytest.raises(ValidationError):
        BrowserSnapshot.model_validate({**base, "columns": ["名称"], "rows": [["x" * 500]] * 41})
    assert BrowserSnapshot.model_validate({**base, "columns": ["名称"], "rows": []}).rows == []


def test_browser_remote_input_and_saved_account() -> None:
    """远程输入只允许定向动作，保留状态需要明确目标账号。"""
    adapter = TypeAdapter(BrowserInput)
    for key in ("ControlOrMeta+A", "Shift+Tab", "Home", "End"):
        assert adapter.validate_python({"kind": "key", "key": key}).model_dump() == {"kind": "key", "key": key}
    with pytest.raises(ValidationError):
        adapter.validate_python({"kind": "key", "key": "Control+KeyL"})
    with pytest.raises(ValidationError):
        adapter.validate_python({"kind": "click", "x": 1.3, "y": 0.5})
    with pytest.raises(ValidationError):
        BrowserCloudStart(url="https://erp.example", columns=["订单"], reuse=True)


def test_browser_tool_follows_default_and_explicit_disable() -> None:
    """默认注册浏览器读取，在运维明确停用时移除入口能力。"""
    base = Settings(_env_file=None, public_app_base_url="https://sequence.example")
    assert base.browser_origin == "https://sequence.example"
    assert build_default_registry(base).resolve("read_browser_result") is not None
    assert BrowserReadService(async_sessionmaker(), base).availability().model_dump() == {
        "local_enabled": True, "cloud_enabled": False,
    }
    disabled = base.model_copy(update={"browser_pilot_enabled": False})
    assert build_default_registry(disabled).resolve("read_browser_result") is None
    override = base.model_copy(update={"browser_allowed_origin": "https://erp.example"})
    assert override.browser_origin == "https://erp.example"


def test_browser_tool_audit_excludes_rows() -> None:
    """审计记录来源和行数，页面数据由原结果权限保护。"""
    spec = browser_read_spec(Settings(_env_file=None))
    audit = spec.audit(spec.args_model.model_validate({"result_id": str(uuid4())}), {
        "url": "https://erp.example/orders", "mode": "cloud", "rows": [["不可进入审计的单元格"]],
    })
    assert audit == {"url": "https://erp.example/orders", "mode": "cloud", "row_count": 1}


@pytest.mark.parametrize(("status", "code", "expected"), [
    (403, "permission_denied", "BROWSER_PERMISSION_DENIED"),
    (502, "page_connection_failed", "BROWSER_SITE_UNREACHABLE"),
    (504, "page_load_timeout", "BROWSER_LOAD_TIMEOUT"),
    (None, "", "BROWSER_RUNNER_TIMEOUT"),
])
async def test_cloud_error_displays_specific_cause(
    monkeypatch: pytest.MonkeyPatch, status: int | None, code: str, expected: str,
) -> None:
    """区分业务权限、站点连接、页面操作和执行器响应超时，不回显上游细节。"""
    client_type = httpx.AsyncClient

    def respond(request: httpx.Request) -> httpx.Response:
        """以固定的响应或超时模拟运行器 HTTP 链路。"""
        if status is None:
            raise httpx.ReadTimeout("internal detail", request=request)
        return httpx.Response(status, json={"code": code, "detail": "internal detail"})

    def client(*, timeout: int, trust_env: bool) -> httpx.AsyncClient:
        """保留原客户端配置，仅替换网络传输。"""
        return client_type(timeout=timeout, trust_env=trust_env, transport=httpx.MockTransport(respond))

    monkeypatch.setattr(httpx, "AsyncClient", client)
    service = BrowserReadService(async_sessionmaker(), Settings(_env_file=None, browser_runner_url="http://runner.test"))
    with pytest.raises(ApplicationError) as error:
        await service._runner("POST", "/sessions/test/ready")
    assert error.value.code == expected
    assert "internal detail" not in error.value.message
