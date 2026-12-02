"""在受控 CLI 上验证会议写操作的审批目标和真实回执。"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.capabilities.spec import ToolContext, ToolSpec
from app.connectors import tmeet_write
from app.connectors.base import ConnectorError
from app.schemas.auth import ResourceScope


def future_times(days: int = 1) -> tuple[str, str]:
    """构造相对当前时钟的带时区测试时段。"""
    start = datetime.now(UTC).replace(microsecond=0) + timedelta(days=days)
    return start.isoformat(), (start + timedelta(hours=1)).isoformat()


def meeting_result(**changes: object) -> dict[str, object]:
    """构造官方 CLI 1.1.0 的成功信封，覆盖常见修改字段。"""
    start, end = future_times()
    return {
        "message": "success",
        "data": {"meeting_info_list": [{
            "meeting_id": "12345", "meeting_code": "987654321", "subject": "原会议",
            "start_time": start, "end_time": end, "status": "待开始", "meeting_type": "普通会议",
            "join_url": "https://meeting.tencent.com/s/fixture", **changes,
        }]},
    }


def spec_for(action: str, command: AsyncMock) -> ToolSpec:
    """从生产工具声明构造测试入口。"""
    definition = next(item for item in tmeet_write.WRITE_TOOLS if item.name == action)
    return tmeet_write.tool_spec(definition, command)


@pytest.fixture
def context(monkeypatch: pytest.MonkeyPatch) -> ToolContext:
    """提供同一个可信 Run 和成员范围，替换外部账号读取。"""
    monkeypatch.setattr(tmeet_write, "_profile_id", AsyncMock(return_value="initial"))
    return cast(ToolContext, SimpleNamespace(run_id=uuid4(), scope=ResourceScope(uuid4(), uuid4())))


async def test_create_reports_only_a_verified_receipt(context: ToolContext) -> None:
    """保留批准时间和响应中的真实 ID，会议主题不进执行审计。"""
    command = AsyncMock(return_value=meeting_result(password="private-value"))
    spec = spec_for("create_meeting", command)
    start, end = future_times()
    args = spec.args_model.model_validate({"subject": "--主题 & 一起安排", "start": start, "end": end})
    assert spec.approval == "always" and not spec.child_allowed
    assert spec.approval_preview is not None
    preview = await spec.approval_preview(args, context)
    assert preview["subject"] == "--主题 & 一起安排"
    assert command.await_count == 0
    result = await spec.handler(context, args)
    command.assert_awaited_once()
    assert command.await_args.args[2] == [
        "create", "--subject=--主题 & 一起安排", f"--start={start}", f"--end={end}",
    ]
    assert isinstance(result, dict) and result["meeting_id"] == "12345"
    assert spec.audit(args, result) == {
        "status": "created", "meeting_code": "987654321", "start": start, "end": end,
        "join_url": "https://meeting.tencent.com/s/fixture",
    }
    with pytest.raises(ConnectorError, match="重新发起审批"):
        await spec.handler(context, args)
    assert command.await_count == 1


async def test_update_rechecks_the_approved_meeting(context: ToolContext) -> None:
    """等待用户期间任何已预览的会议信息变化都会停止执行。"""
    before = meeting_result()
    command = AsyncMock(side_effect=[before, meeting_result(subject="另一个标题")])
    spec = spec_for("update_meeting", command)
    start, end = future_times(days=2)
    args = spec.args_model.model_validate({"meeting_id": "12345", "start": start, "end": end})
    assert spec.approval_preview is not None
    approval = await spec.approval_preview(args, context)
    assert approval["subject"] == "原会议"
    assert isinstance(approval["start"], dict) and approval["start"]["after"] == start
    with pytest.raises(ConnectorError, match="会议信息已变化"):
        await spec.handler(context, args)
    assert [call.args[2][0] for call in command.await_args_list] == ["get", "get"]


@pytest.mark.parametrize(("action", "flags", "status"), [
    ("update_meeting", "update", "updated"), ("cancel_meeting", "cancel", "cancelled"),
])
async def test_modify_or_cancel_single_meeting_after_approval(
    context: ToolContext, action: str, flags: str, status: str,
) -> None:
    """只处理审批时显示的真实会议，取消成功可以没有响应数据。"""
    before = meeting_result()
    command = AsyncMock(side_effect=[before, before, {"message": "success"}])
    spec = spec_for(action, command)
    arguments = {"meeting_id": "12345"}
    if action == "update_meeting":
        arguments["start"], arguments["end"] = future_times(days=2)
    args = spec.args_model.model_validate(arguments)
    assert spec.approval_preview is not None
    preview = await spec.approval_preview(args, context)
    assert preview["meeting_code"] == "987654321"
    result = await spec.handler(context, args)
    assert isinstance(result, dict) and result["status"] == status
    assert [call.args[2][0] for call in command.await_args_list] == ["get", "get", flags]
    assert command.await_args.args[2][1] == "--meeting-id=12345"


async def test_recurring_meeting_never_requests_cancel_approval(context: ToolContext) -> None:
    """周期性会议不能被单次取消工具误操作。"""
    command = AsyncMock(return_value=meeting_result(meeting_type="周期性会议"))
    spec = spec_for("cancel_meeting", command)
    args = spec.args_model.model_validate({"meeting_id": "12345"})
    assert spec.approval_preview is not None
    with pytest.raises(ConnectorError, match="普通单次"):
        await spec.approval_preview(args, context)
    assert command.await_count == 1 and command.await_args.args[2][0] == "get"


async def test_no_retry_on_uncertain_meeting_result(context: ToolContext) -> None:
    """请求发出后超时只上报结果待核对，保留一次执行限制。"""
    command = AsyncMock(side_effect=ConnectorError("timeout", "fixture timeout"))
    spec = spec_for("create_meeting", command)
    start, end = future_times()
    args = spec.args_model.model_validate({"subject": "测试", "start": start, "end": end})
    assert spec.approval_preview is not None
    await spec.approval_preview(args, context)
    with pytest.raises(ConnectorError) as error:
        await spec.handler(context, args)
    assert error.value.code == "outcome_unknown"
    assert command.await_count == 1


def test_write_params_require_explicit_time_and_id() -> None:
    """无时区或可插入 CLI 选项的会议 ID 无法进入审批。"""
    with pytest.raises(ValidationError):
        tmeet_write.CreateMeetingArgs.model_validate({
            "subject": "测试", "start": "2099-01-02T09:00", "end": "2099-01-02T10:00",
        })
    with pytest.raises(ValidationError):
        tmeet_write.CancelMeetingArgs.model_validate({"meeting_id": "--option"})
