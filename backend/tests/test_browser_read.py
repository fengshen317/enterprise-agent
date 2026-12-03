"""测试浏览器试点的输入与模型输出边界。"""

from uuid import uuid4

import pytest
from pydantic import TypeAdapter, ValidationError

from app.capabilities.builtins.browser import browser_read_spec
from app.capabilities.registry import build_default_registry
from app.core.config import Settings
from app.core.errors import ApplicationError
from app.schemas.browser import BrowserCloudStart, BrowserInput, BrowserSnapshot, page_origin, page_url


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
    with pytest.raises(ValidationError):
        adapter.validate_python({"kind": "key", "key": "Control+KeyL"})
    with pytest.raises(ValidationError):
        adapter.validate_python({"kind": "click", "x": 1.3, "y": 0.5})
    with pytest.raises(ValidationError):
        BrowserCloudStart(url="https://erp.example", columns=["订单"], reuse=True)


def test_browser_tool_is_opt_in_and_audit_excludes_rows() -> None:
    """默认不暴露试点工具，启用后审计也不含页面数据。"""
    base = Settings(_env_file=None)
    assert build_default_registry(base).resolve("read_browser_result") is None
    enabled = base.model_copy(update={"browser_pilot_enabled": True, "browser_allowed_origin": "https://erp.example"})
    assert build_default_registry(enabled).resolve("read_browser_result") is not None
    spec = browser_read_spec(enabled)
    audit = spec.audit(spec.args_model.model_validate({"result_id": str(uuid4())}), {
        "url": "https://erp.example/orders", "mode": "cloud", "rows": [["不可进入审计的单元格"]],
    })
    assert audit == {"url": "https://erp.example/orders", "mode": "cloud", "row_count": 1}
