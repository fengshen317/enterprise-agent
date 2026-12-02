"""从问答预约、改期或取消本人腾讯会议。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

from app.capabilities.spec import ToolContext, ToolSpec
from app.connectors.base import ConnectorError, ConnectorToolDef, make_tool_key
from app.connectors.cli import resolve_cli_path
from app.schemas.auth import ResourceScope
from app.services.personal_credentials import read_credentials

_READ_TIMEOUT = 12
_WRITE_TIMEOUT = 25
_EXECUTION_TIMEOUT = _READ_TIMEOUT + _WRITE_TIMEOUT + 5
_JOIN_HOSTS = frozenset({"meeting.tencent.com", "wemeet.qq.com"})
_UPCOMING = ("待开始", "MEETING_STATE_INIT")
_NORMAL_MEETING = (0, "0", "普通会议")

type MeetingCommand = Callable[[ResourceScope, str, list[str], int], Awaitable[object]]


@dataclass(frozen=True)
class _Meeting:
    """审批所见的会议状态，执行前与上游再核对。"""

    subject: str
    code: str | None
    start: datetime
    end: datetime
    join_url: str | None


@dataclass(frozen=True)
class _ApprovedTarget:
    """等待期间仅在当前工具调用内保存的绑定和快照。"""

    run_id: UUID
    scope: ResourceScope
    profile_id: str
    meeting: _Meeting | None


class _MeetingArgs(BaseModel):
    """模型只能传业务参数，审批快照由服务端准备。"""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    _target: _ApprovedTarget | None = PrivateAttr(default=None)


class _ScheduleArgs(_MeetingArgs):
    """时间须明确到开始、结束和时区。"""

    start: AwareDatetime = Field(description="开始时间，ISO 8601 且包含时区偏移，例如 2026-12-03T14:00:00+08:00")
    end: AwareDatetime = Field(description="结束时间，ISO 8601 且包含时区偏移")

    @field_validator("start", "end", mode="before")
    @classmethod
    def _iso_time(cls, value: object) -> object:
        """避免把不透明时间戳或日期误当作批准时间。"""
        if not isinstance(value, str) or "T" not in value or len(value) > 35:
            raise ValueError("会议时间必须为带时区的 ISO 8601 日期时间")
        return value

    @model_validator(mode="after")
    def _check_window(self) -> "_ScheduleArgs":
        """只允许有正长度的会议时段。"""
        if self.start >= self.end:
            raise ValueError("结束时间必须晚于开始时间")
        return self


class CreateMeetingArgs(_ScheduleArgs):
    """预约单次腾讯会议所需信息。"""

    subject: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f\x7f]+$", description="会议主题")


class UpdateMeetingArgs(_ScheduleArgs):
    """已核对的会议 ID 和新的完整时段。"""

    meeting_id: str = Field(pattern=r"^[0-9]{1,40}$", description="通过腾讯会议查询取得的会议 ID")


class CancelMeetingArgs(_MeetingArgs):
    """取消已经查到具体身份的会议。"""

    meeting_id: str = Field(pattern=r"^[0-9]{1,40}$", description="通过腾讯会议查询取得的会议 ID")


_ACTIONS: dict[str, tuple[type[_MeetingArgs], str, str, str]] = {
    "create_meeting": (CreateMeetingArgs, "预约腾讯会议", "create", "created"),
    "update_meeting": (UpdateMeetingArgs, "修改腾讯会议时间", "update", "updated"),
    "cancel_meeting": (CancelMeetingArgs, "取消腾讯会议", "cancel", "cancelled"),
}
WRITE_TOOLS = tuple(
    ConnectorToolDef(
        name,
        f"{label}。仅处理普通单次会议，执行前需要用户审批。",
        model.model_json_schema(),
        "delete" if name == "cancel_meeting" else "write",
        "always",
    )
    for name, (model, label, _, _) in _ACTIONS.items()
)


def native_tmeet_path(value: str) -> str:
    """Windows 上对业务参数使用原生可执行文件，避开 npm 批处理转义。"""
    executable = Path(resolve_cli_path(value))
    if executable.suffix.lower() not in {".cmd", ".bat"}:
        return str(executable)
    package = Path("@tencentcloud/tmeet/dist/tmeet-Windows-x86_64.exe")
    for root in (executable.parent.parent, executable.parent / "node_modules"):
        candidate = root / package
        if candidate.is_file():
            return str(candidate.resolve())
    raise ConnectorError("not_configured", "请为腾讯会议配置官方原生可执行文件")


def _date(value: object) -> datetime | None:
    """兼容 CLI 的 ISO 输出及上游原始秒级时间戳。"""
    if not isinstance(value, (int, str)) or isinstance(value, bool):
        return None
    try:
        raw = str(value)
        if raw.isascii() and raw.isdecimal() and 9 <= len(raw) <= 11:
            return datetime.fromtimestamp(int(raw), UTC)
        parsed = datetime.fromisoformat(raw)
        return parsed if parsed.utcoffset() is not None else None
    except (OSError, OverflowError, ValueError):
        return None


def _join_url(value: object) -> str | None:
    """仅采用腾讯会议官方 HTTPS 邀请地址。"""
    if not isinstance(value, str) or len(value) > 500 or any(c.isspace() or ord(c) < 32 for c in value):
        return None
    try:
        url = urlsplit(value)
        if url.scheme == "https" and url.hostname in _JOIN_HOSTS and url.username is None and url.port in (None, 443):
            return value
    except ValueError:
        return None
    return None


def _record(data: object, meeting_id: str | None = None) -> dict[str, object]:
    """解包固定版 CLI 返回的会议列表，按 ID 精确定位。"""
    if not isinstance(data, dict):
        return {}
    rows = data.get("meeting_info_list")
    if isinstance(rows, list):
        matches = [item for item in rows if isinstance(item, dict)
                   and (meeting_id is None or item.get("meeting_id") == meeting_id)]
        return matches[0] if len(matches) == 1 else {}
    return data if meeting_id is None or data.get("meeting_id") == meeting_id else {}


def _meeting_code(value: object) -> str | None:
    """仅向回执传递官方数字会议号。"""
    if isinstance(value, str) and value.isascii() and value.isdecimal() and 1 <= len(value) <= 20:
        return value
    return None


def _current_meeting(response: object, meeting_id: str) -> _Meeting:
    """验证真实目标、原时段和可修改状态，拒绝误改周期会议。"""
    if not isinstance(response, dict) or response.get("message") != "success":
        raise ConnectorError("upstream_error", "腾讯会议未返回可核对的详情")
    row = _record(response.get("data"), meeting_id)
    if not row:
        raise ConnectorError("not_found", "找不到该会议，请重新查询")
    # 有些普通会议详情省略 meeting_type。周期配置或子会议列表仍能识别出周期会议。
    if (row.get("meeting_type", 0) not in _NORMAL_MEETING
            or row.get("recurring_rule") or row.get("recurring_rule_id") or row.get("sub_meeting_list")):
        raise ConnectorError("meeting_unsupported", "当前仅支持改期或取消普通单次会议")
    if row.get("status") not in _UPCOMING:
        raise ConnectorError("meeting_not_upcoming", "当前只能改期或取消待开始的会议")
    start, end = _date(row.get("start_time")), _date(row.get("end_time"))
    subject = row.get("subject")
    if start is None or end is None or not isinstance(subject, str) or not subject.strip() or len(subject) > 500:
        raise ConnectorError("invalid_output", "腾讯会议详情缺少可核对的主题或时间")
    return _Meeting(subject, _meeting_code(row.get("meeting_code")), start, end, _join_url(row.get("join_url")))


async def _profile_id(context: ToolContext) -> str:
    """按当前可信空间和用户获取腾讯会议绑定。"""
    async with context.factory() as session:
        credentials = await read_credentials(session, context.settings, context.scope, "tmeet")
    return credentials["profile_id"]


def _check_future(start: datetime) -> None:
    """等待审批后，原定和新定的会议仍必须尚未开始。"""
    if start <= datetime.now(UTC):
        raise ConnectorError("meeting_not_upcoming", "会议时间已到，请重新选择时间")


def tool_spec(definition: ConnectorToolDef, command: MeetingCommand) -> ToolSpec:
    """组装需要逐次确认的会议写工具，使用用户隔离的 CLI。"""
    model, label, action, status = _ACTIONS[definition.name]

    async def read_target(context: ToolContext, profile_id: str, meeting_id: str) -> _Meeting:
        """按会议 ID 读取真实目标，不接受模型代填原会议信息。"""
        response = await command(context.scope, profile_id, ["get", f"--meeting-id={meeting_id}"], _READ_TIMEOUT)
        target = _current_meeting(response, meeting_id)
        _check_future(target.start)
        return target

    async def preview(arguments: BaseModel, context: ToolContext) -> dict[str, object]:
        """在审批卡上展示将要执行的确切动作和真实目标。"""
        assert isinstance(arguments, _MeetingArgs)
        profile_id = await _profile_id(context)
        candidate: dict[str, object] = {"summary": label}
        target = None
        if isinstance(arguments, (CancelMeetingArgs, UpdateMeetingArgs)):
            target = await read_target(context, profile_id, arguments.meeting_id)
            candidate.update(subject=target.subject, meeting_id=arguments.meeting_id, meeting_code=target.code)
            candidate.update(start=target.start.isoformat(), end=target.end.isoformat())
        if isinstance(arguments, CreateMeetingArgs):
            candidate.update(
                subject=arguments.subject, start=arguments.start.isoformat(), end=arguments.end.isoformat(),
            )
        if isinstance(arguments, UpdateMeetingArgs) and target is not None:
            candidate.update(
                start={"before": target.start.astimezone(arguments.start.tzinfo).isoformat(),
                       "after": arguments.start.isoformat()},
                end={"before": target.end.astimezone(arguments.end.tzinfo).isoformat(),
                     "after": arguments.end.isoformat()},
            )
        if isinstance(arguments, _ScheduleArgs):
            _check_future(arguments.start)
        if isinstance(arguments, CancelMeetingArgs):
            candidate["effect"] = "取消后，参会人将无法加入此会议。"
        arguments._target = _ApprovedTarget(context.run_id, context.scope, profile_id, target)
        return candidate

    async def execute(context: ToolContext, arguments: BaseModel) -> object:
        """核对绑定和会议未变，再单次执行已审批命令。"""
        assert isinstance(arguments, _MeetingArgs)
        approved, arguments._target = arguments._target, None
        if (approved is None or approved.run_id != context.run_id or approved.scope != context.scope
                or approved.profile_id != await _profile_id(context)):
            raise ConnectorError("approval_target_changed", "会议账号绑定已变化，请重新发起审批")
        command_args = [action]
        receipt: dict[str, object] = {"status": status}
        if isinstance(arguments, CreateMeetingArgs):
            command_args.append(f"--subject={arguments.subject}")
        if isinstance(arguments, (CancelMeetingArgs, UpdateMeetingArgs)):
            current = await read_target(context, approved.profile_id, arguments.meeting_id)
            if current != approved.meeting:
                raise ConnectorError("approval_target_changed", "会议信息已变化，请重新核对并审批")
            command_args.append(f"--meeting-id={arguments.meeting_id}")
            receipt.update(meeting_id=arguments.meeting_id, meeting_code=current.code)
            if action == "update":
                receipt["join_url"] = current.join_url
        if isinstance(arguments, _ScheduleArgs):
            _check_future(arguments.start)
            start, end = arguments.start.isoformat(), arguments.end.isoformat()
            command_args.extend((f"--start={start}", f"--end={end}"))
            receipt.update(start=start, end=end)

        try:
            response = await command(context.scope, approved.profile_id, command_args, _WRITE_TIMEOUT)
        except ConnectorError as exc:
            if exc.code in {"timeout", "network_error", "invalid_output"}:
                raise ConnectorError("outcome_unknown", "未收到腾讯会议的确定结果，请到腾讯会议核对") from None
            raise
        if not isinstance(response, dict) or response.get("message") != "success":
            raise ConnectorError("outcome_unknown", "未收到腾讯会议的确定结果，请到腾讯会议核对")
        if isinstance(arguments, CreateMeetingArgs):
            row = _record(response.get("data"))
            identifier = row.get("meeting_id")
            if not isinstance(identifier, str) or not identifier.isascii() or not identifier.isdecimal():
                raise ConnectorError("outcome_unknown", "腾讯会议尚未返回会议 ID，请到腾讯会议核对")
            receipt.update(
                meeting_id=identifier, meeting_code=_meeting_code(row.get("meeting_code")),
                join_url=_join_url(row.get("join_url")),
            )
        return {key: value for key, value in receipt.items() if value is not None}

    def audit(arguments: BaseModel, result: object) -> dict[str, object]:
        """只保存执行回执所需的状态、会议号、时间和邀请链接。"""
        if not isinstance(result, dict):
            return {}
        return {name: result[name] for name in ("status", "meeting_code", "start", "end", "join_url") if name in result}

    return ToolSpec(
        key=make_tool_key("tmeet", definition.name), version=1, display_name=label, description=definition.description,
        args_model=model, risk=definition.risk, approval="always", timeout_seconds=_EXECUTION_TIMEOUT, quota_per_run=3,
        handler=execute, audit=audit, approval_preview=preview, child_allowed=False,
        source="connector", connector_key="tmeet",
    )
