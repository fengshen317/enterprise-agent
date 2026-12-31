"""在问答、已配对设备与远端执行器之间交接浏览器任务。"""

import re
from dataclasses import dataclass
from urllib.parse import quote, urlsplit
from uuid import UUID, uuid4

from sqlalchemy import Select, String, cast, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApplicationError
from app.models.agent import WorkspaceToolPolicy
from app.models.browser import BrowserRecord
from app.models.conversation import Conversation, Message, Run
from app.models.identity import User
from app.schemas.auth import ResourceScope
from app.schemas.browser import BrowserMode, BrowserSnapshot, page_origin, page_url
from app.schemas.browser_task import (
    BROWSER_TASK_TOOL,
    BrowserDeviceTask,
    BrowserDeviceView,
    BrowserFormPreview,
    BrowserPageAction,
    BrowserPageOverview,
    BrowserTaskArgs,
    BrowserTaskDefer,
    BrowserTaskResult,
    BrowserTaskView,
    BrowserWorkflowState,
)
from app.services.browser_read import READ_TTL, BrowserReadService, _digest, _now, _owned
from app.services.browserskill_tasks import device_for, routing

_LOCAL = r"(?:本地|本机|这台电脑)(?:的)?(?:浏览器)?"
_CLOUD = r"(?:远端|远程|云端)(?:的)?(?:浏览器)?"
_EXPLICIT = r"(?<!不)(?<!别)(?<!不要)(?:请用|使用|用|通过|在|选择|走)\s*"
_EITHER = r"\s*(?:还是|或者|或|和|与|/|、)\s*"
_REFUSE_MODE = re.compile(
    rf"(?:不要|别|禁止|不能|不想|不必|无需|不)\s*(?:再)?(?:使用|用|通过|在|选择|走)?\s*(?P<mode>{_LOCAL}|{_CLOUD})"
)
_DEVICE_LIMIT = 10
_TASK_SCAN_LIMIT = 40
_MAX_WORKFLOW_STEPS = 10
_MAX_BSK_STEPS = 30
_URL_SAFE = "/?:%#[]@!$&'()*+,;=-._~"
_PERCENT_ESCAPE = re.compile(r"%[0-9a-fA-F]{2}")
_USER_PAGE_URL = re.compile(r'''https?://[^\s<>"'`，。；、？！【】（）“”]+''', re.IGNORECASE)
_CURRENT_PAGE = re.compile(r"当前(?:的)?(?:网页|页面|标签)|这个页面")


_CHINESE_LINK_SUFFIX = re.compile(
    r"(?<=[A-Za-z0-9_~%])(?:这(?:个|一)?|该|的)(?:网站|网页|页面|网址|链接|地址)"
    r"(?:[\u3400-\u9fff]+)?$"
    r"|(?<=[A-Za-z0-9_~%])(?:请(?:帮我)?|帮我|麻烦(?:你)?|能(?:不能)?|可以)?"
    r"(?:看看|查看|看一下|读取|抓取|提取|分析|总结|浏览|打开|获取|访问)[\u3400-\u9fff]*$"
)


def _bare_page_urls(message: str) -> list[tuple[str, str]]:
    """保留显式链接；裸 URL 后紧贴常用中文说明时识别地址边界。"""
    urls = []
    for match in _USER_PAGE_URL.finditer(message):
        raw = match.group()
        previous = message[match.start() - 1] if match.start() else ""
        trimmed = raw.rstrip(".,!?;)]")
        candidates = (raw,) if previous == "<" or raw == trimmed else (raw, trimmed)
        for candidate in candidates:
            clean = candidate if previous and previous in "<([" else _CHINESE_LINK_SUFFIX.sub("", candidate)
            urls.append((candidate, clean))
    return urls


_OVERVIEW_PREFIX = re.compile(
    rf"(?:\s*(?:请)?(?:使用|用|通过)\s*(?:{_LOCAL}|{_CLOUD})\s*)?"
    r"(?:请)?(?:帮我)?(?:看下|看一下|看看|看一看|查看|打开|浏览)?\s*"
)
_OVERVIEW_SUFFIX = re.compile(r"(?:(?:这个|该)(?:网站|网页|页面|网址|链接|地址))?[。！!.？?]?\s*")


def direct_browser_overview_url(message: str) -> str | None:
    """只有单个裸网址和简单查看请求可直接走概览入口。"""
    text = message.strip()
    matches = list(_USER_PAGE_URL.finditer(text))
    if len(matches) != 1:
        return None
    match = matches[0]
    raw = match.group()
    prefix, suffix = text[:match.start()], text[match.end():]
    if prefix == "<" and suffix == ">":
        candidate = raw
    else:
        candidate = _CHINESE_LINK_SUFFIX.sub("", raw)
        suffix = raw[len(candidate):] + suffix
        if not _OVERVIEW_PREFIX.fullmatch(prefix) or not _OVERVIEW_SUFFIX.fullmatch(suffix):
            return None
    try:
        return page_url(candidate)
    except ApplicationError:
        return None


def _browser_target(value: str, messages: list[str]) -> str:
    """只在用户原话印证时去除模型一并传入的中文说明。"""
    target = page_url(value)
    key = _tab_key(target)
    for message in messages:
        for raw, cleaned in _bare_page_urls(message):
            if raw == cleaned:
                continue
            try:
                if _tab_key(raw) == key:
                    return page_url(cleaned)
            except ApplicationError:
                continue
    return target


def requested_browser_mode(message: str) -> BrowserMode | None:
    """仅提取明确选择，避免把无关的普通对话识别为浏览器任务。"""
    if re.search(f"{_LOCAL}{_EITHER}{_CLOUD}|{_CLOUD}{_EITHER}{_LOCAL}", message):
        return None
    local = re.search(_EXPLICIT + _LOCAL, message) or re.search(r"^\s*" + _LOCAL + r"\s*(?:执行|运行|跑)", message)
    cloud = re.search(_EXPLICIT + _CLOUD, message) or re.search(
        r"^\s*" + _CLOUD + r"\s*(?:执行|运行|跑|打开|访问|查看|读取|查询)", message,
    )
    if bool(local) == bool(cloud):
        return None
    return "local" if local else "cloud"


def browser_task_mode(messages: list[str]) -> BrowserMode | None:
    """仅在浏览器任务中默认本机，先看最新指令，再看原目标，禁止把否定指令当授权。"""
    for message in messages:
        text = _USER_PAGE_URL.sub(" ", message)
        excluded = {
            "local" if re.fullmatch(_LOCAL, match["mode"]) else "cloud"
            for match in _REFUSE_MODE.finditer(text)
        }
        mode = requested_browser_mode(_REFUSE_MODE.sub(" ", text))
        if mode and mode not in excluded:
            return mode
        if "local" in excluded:
            # 不能未经指定将站点交给云端。
            return None
        if "cloud" in excluded:
            return "local"
    return "local"


def _tab_key(value: str) -> tuple[tuple[str, str | None, int], str, str, str]:
    """匹配确定的来源、页面路径、查询参数与单页应用的路由。"""
    url = urlsplit(page_url(value))
    path, query, fragment = (
        _PERCENT_ESCAPE.sub(lambda match: match.group().upper(), quote(part, safe=_URL_SAFE))
        for part in (url.path or "/", url.query, url.fragment)
    )
    return page_origin(value), path, query, fragment


def user_named_browser_page(target: str, messages: list[str]) -> bool:
    """只自动打开用户在本次目标中写明的页面，模型发现的链接交给人确认。"""
    expected = _tab_key(target)
    for message in messages:
        for _, candidate in _bare_page_urls(message):
            try:
                if _tab_key(candidate) == expected:
                    return True
            except ApplicationError:
                continue
    return False


async def conversation_entry(
    db: AsyncSession, scope: ResourceScope, conversation: UUID, device: UUID,
) -> tuple[str, tuple[str, str] | None]:
    """只复用同一会话、账号和设备仍有效的用户指定入口，派生任务不能延长原授权。"""
    payload = BrowserRecord.payload
    tasks = _owned(scope, "task").where(
        payload["conversation_id"].astext == str(conversation),
        payload["mode"].astext == "local", payload["bsk_device"].astext == str(device),
        payload["automatic_target_confirmed"].as_boolean().is_(True),
        payload["status"].astext == "completed", payload["operation"].astext.in_(("overview", "read", "workflow")),
    )
    entries = list(await db.scalars(tasks.where(
        payload["inherited_entry"].as_boolean().is_not(True),
        payload["agent_phase"].astext.is_(None) | payload["agent_phase"].astext.in_(("query", "page", "jump")),
    ).with_only_columns(payload["url"].astext).distinct().limit(2)))
    if len(entries) != 1 or not entries[0]:
        return "", None
    latest = await db.scalar(tasks.order_by(BrowserRecord.created_at.desc()).limit(1))
    if not latest or latest.payload.get("url") != entries[0]:
        return "", None
    bounds = latest.payload.get("quality_dates")
    if isinstance(bounds, list) and len(bounds) == 2 and all(isinstance(item, str) for item in bounds):
        return entries[0], (bounds[0], bounds[1])
    return entries[0], None


def _active_task(query: Select[tuple[BrowserRecord]]) -> Select[tuple[BrowserRecord]]:
    """只有在当前对话里仍待处理的卡片才能领取或改变任务。"""
    return query.join(Message, BrowserRecord.payload["run_id"].astext == cast(Message.run_id, String)).join(
        Conversation, Conversation.id == Message.conversation_id
    ).where(
        Conversation.status == "active", Message.role == "assistant",
        Message.sequence == Conversation.next_message_sequence - 1,
        Message.clarification["status"].astext == "pending",
        Message.clarification["browser_task_id"].astext == cast(BrowserRecord.id, String),
    )


async def task_for_clarification(
    db: AsyncSession, conversation: Conversation, identifier: UUID, question_id: UUID,
) -> BrowserRecord | None:
    """从同一事务查找与该问答卡片一一对应的任务。"""
    if conversation.created_by_user_id is None or conversation.workspace_id is None:
        return None
    scope = ResourceScope(conversation.created_by_user_id, conversation.workspace_id)
    record = await db.scalar(_owned(scope, "task")
        .where(BrowserRecord.id == identifier, BrowserRecord.payload["conversation_id"].astext == str(conversation.id),
               BrowserRecord.payload["run_id"].astext == str(question_id)))
    return record


async def workflow_evidence(db: AsyncSession, task: BrowserRecord) -> list[dict[str, object]]:
    """保留同一浏览器任务中已经读取过的分页证据。"""
    scope = ResourceScope(task.user_id, task.workspace_id)
    rows = await db.scalars(_owned(scope, "task").where(
        BrowserRecord.payload["workflow_id"].astext == task.payload["workflow_id"],
        BrowserRecord.payload["conversation_id"].astext == task.payload["conversation_id"],
        BrowserRecord.payload["status"].astext == "completed",
        BrowserRecord.payload["workflow_step"].as_integer() < task.payload["workflow_step"],
    ).order_by(BrowserRecord.payload["workflow_step"].as_integer()).limit(_MAX_BSK_STEPS))
    revision = task.payload.get("data_epoch", 0)
    return [
        {
            "步骤": row.payload["workflow_step"], "动作": row.payload.get("action"),
            "来源": row.payload["result"]["url"],
            **({"数据来源编号": str(row.id), "表格": row.payload["result"]["tables"]}
               if row.payload.get("data_epoch", 0) == revision and not row.payload["result"].get("step_issue")
               else {"结果状态": "保留执行记录，数据不用于当前查询范围"}),
        }
        for row in rows
    ]


@dataclass(frozen=True)
class BrowserTaskService:
    """使设备和云浏览器共用同一个有归属、有时限的问答任务。"""

    browser: BrowserReadService

    @staticmethod
    async def _require_workspace(db: AsyncSession, scope: ResourceScope) -> None:
        """任务等待用户操作期间仍会检查连接器工具是否被停用。"""
        enabled = await db.scalar(select(WorkspaceToolPolicy.enabled).where(
            WorkspaceToolPolicy.workspace_id == scope.workspace_id, WorkspaceToolPolicy.tool_key == BROWSER_TASK_TOOL,
        ))
        if enabled is False:
            raise ApplicationError("TOOL_NOT_ALLOWED", "当前空间已停用浏览器任务", 403)

    def _view(self, record: BrowserRecord) -> BrowserTaskView:
        """呈现结果及当前部署允许选择的执行方式。"""
        payload = record.payload
        availability = self.browser.availability()
        return BrowserTaskView.model_validate({
            **payload, **availability.model_dump(), "id": record.id,
            "url": page_url(payload["url"], redact=payload["status"] == "completed") if payload["url"] else "",
        })

    async def create(
        self, scope: ResourceScope, conversation_id: UUID, run_id: UUID, arguments: BrowserTaskArgs,
    ) -> BrowserTaskView:
        """用可信的用户发言确定执行端，并按原运行幂等创建任务。"""
        if not self.browser.availability().local_enabled:
            raise ApplicationError("BROWSER_DISABLED", "当前部署已停用浏览器连接器", 409)
        lookup = _digest(f"browser-task:{run_id}")
        async with self.browser.factory.begin() as db:
            await self._require_workspace(db, scope)
            run = await db.scalar(select(Run).where(Run.id == run_id, Run.conversation_id == conversation_id)
                                  .with_for_update())
            if run is None or run.status != "running":
                raise ApplicationError("BROWSER_TASK_NOT_ACTIVE", "当前问答已结束", 409)
            existing = await db.scalar(_owned(scope, "task").where(BrowserRecord.lookup == lookup))
            if existing is not None:
                return self._view(existing)
            goal_sequence = (run.clarification_context or {}).get("goal_sequence")
            sequences = [run.input_sequence] + ([goal_sequence] if isinstance(goal_sequence, int) else [])
            messages = list(await db.scalars(select(Message.content).where(
                Message.conversation_id == conversation_id, Message.sequence.in_(sequences), Message.role == "user",
            ).order_by(Message.sequence.desc())))
            target = _browser_target(arguments.url, messages) if arguments.url else ""
            mode = browser_task_mode(messages)
            task_id = uuid4()
            carry: dict[str, str | int | bool | list[str]] = {}
            if arguments.operation == "workflow":
                previous = await self._previous_workflow(db, scope, conversation_id, run, target)
                if previous is not None:
                    self._validate_workflow_action(arguments.action, previous)
                    target = previous.payload["url"]
                    mode = previous.payload["mode"]
                    carry = {
                        "workflow_id": previous.payload["workflow_id"],
                        "workflow_step": previous.payload["workflow_step"] + 1,
                        "automatic_target_confirmed": previous.payload["automatic_target_confirmed"],
                        "table_focus": arguments.table_focus or previous.payload.get("table_focus", []),
                        "data_epoch": previous.payload.get("data_epoch", 0) + int(
                            arguments.action is not None and arguments.action.kind == "filter"
                        ),
                    }
                    if previous.payload.get("cloud_session_id"):
                        carry["cloud_session_id"] = previous.payload["cloud_session_id"]
                    if previous.payload.get("automatic_device_id"):
                        carry["workflow_device_id"] = previous.payload["automatic_device_id"]
                    if previous.payload.get("browserskill"):
                        bound = await device_for(db, scope, previous.payload["bsk_device"])
                        if not bound or not self.browser.settings.browserskill_enabled:
                            raise ApplicationError("BSK_GONE", "原设备不可用，请重新发起浏览器任务。", 409)
                        carry.update(routing(bound, arguments.action, True))
                        for key in ("bsk_session", "bsk_tab", "bsk_context"):
                            carry[key] = previous.payload[key]
                        if previous.payload.get("bsk_borrowed"):
                            carry.update(bsk_borrowed=previous.payload["bsk_borrowed"],
                                         tab_status=previous.payload["tab_status"])
                        if arguments.action and arguments.action.kind == "click" and not re.search(
                            r"下一页|上一页|\b(next|previous)\b", arguments.action.label, re.I
                        ):
                            carry["data_epoch"] = previous.payload.get("data_epoch", 0) + 1
                elif arguments.action is not None:
                    raise ApplicationError("BROWSER_OBSERVATION_REQUIRED", "请先读取目标页面的可用查询控件", 422)
                else:
                    carry = {"workflow_id": str(task_id), "workflow_step": 1, "data_epoch": 0}
            if not target and (mode != "local" or not any(
                requested_browser_mode(message) == "local" or _CURRENT_PAGE.search(message)
                for message in messages
            )):
                raise ApplicationError("BROWSER_TARGET_REQUIRED", "需要网站地址，或请用户指定使用当前本机标签页", 422)
            status = "waiting_device" if mode == "local" else "waiting_cloud" if mode == "cloud" else "choose_mode"
            if (mode == "local" and self.browser.settings.browserskill_enabled and target
                    and arguments.operation != "fill_preview"
                    and carry.get("workflow_step", 1) == 1):
                device = await device_for(db, scope)
                if device:
                    confirmed = user_named_browser_page(target, messages)
                    if (not confirmed and arguments.operation == "workflow" and not arguments.action
                            and len(messages) == 1):
                        # 再从当前用户原话复核，模型传入的地址本身不构成授权。
                        from app.agents.browser_query import Query

                        entry, dates = await conversation_entry(db, scope, conversation_id, device.id)
                        query = Query.from_goal(messages[0], entry=entry, previous=dates)
                        if query and query.quality and entry == target == query.url:
                            confirmed = True
                            carry.update(automatic_target_confirmed=True, inherited_entry=True)
                    carry.update(routing(device, None, confirmed))
            record = BrowserRecord(
                id=task_id, workspace_id=scope.workspace_id, user_id=scope.user_id, kind="task", lookup=lookup,
                expires_at=_now() + READ_TTL,
                payload={**arguments.model_dump(mode="json"), "url": target, "mode": mode, "status": status,
                         "run_id": str(run_id), "conversation_id": str(conversation_id),
                         "automatic_target_confirmed": bool(target) and user_named_browser_page(target, messages),
                         **carry},
            )
            run.work_id = run.work_id or run.id
            db.add(record)
            await db.flush()
            view = self._view(record)
        if mode == "cloud":
            return await self.execute_cloud(scope, view.id, before_card=True)
        return view

    @staticmethod
    async def _previous_workflow(
        db: AsyncSession, scope: ResourceScope, conversation_id: UUID, run: Run, target: str,
    ) -> BrowserRecord | None:
        """从服务端已保存的问答上下文继承同一任务链，禁止模型指定浏览器会话编号。"""
        previous_id = (run.clarification_context or {}).get("browser_workflow_id")
        if not isinstance(previous_id, str):
            return None
        previous = await db.scalar(_owned(scope, "task").where(
            BrowserRecord.id == UUID(previous_id),
            BrowserRecord.payload["conversation_id"].astext == str(conversation_id),
            BrowserRecord.payload["status"].astext == "completed",
            BrowserRecord.payload["operation"].astext == "workflow",
        ))
        if previous is None:
            return None
        if target and _tab_key(previous.payload["url"]) != _tab_key(target):
            raise ApplicationError("BROWSER_WRONG_PAGE", "请沿用原任务的起始网页地址", 422)
        limit = _MAX_BSK_STEPS if previous.payload.get("browserskill") else _MAX_WORKFLOW_STEPS
        if previous.payload["workflow_step"] >= limit:
            raise ApplicationError("BROWSER_WORKFLOW_LIMIT", "已达到本次网页任务的步骤上限，请根据已读数据回答", 409)
        return previous

    @staticmethod
    def _validate_workflow_action(action: BrowserPageAction | None, previous: BrowserRecord) -> None:
        """只允许从上一帧实际看到的唯一控件中选一步。"""
        if action is None:
            return
        state = BrowserWorkflowState.model_validate(previous.payload["result"])
        matched = [
            control for control in state.controls if control.kind == action.kind and control.label == action.label
        ]
        if len(matched) != 1:
            raise ApplicationError("BROWSER_STALE_CONTROL", "请根据最新网页结果选择可用的查询控件和筛选值", 422)
        options = matched[0].options
        if options is not None and not any(action.value in (option.value, option.label) for option in options):
            raise ApplicationError("BROWSER_STALE_CONTROL", "请根据最新网页结果选择可用的筛选值", 422)

    async def _get(
        self, db: AsyncSession, scope: ResourceScope, identifier: UUID, *, active: bool = False, lock: bool = False,
    ) -> BrowserRecord:
        """查询必须持有用户与空间身份，变更还需核对任务的卡片有效性。"""
        query = _owned(scope, "task").where(BrowserRecord.id == identifier)
        if active:
            await self._require_workspace(db, scope)
            query = _active_task(query)
        if lock:
            query = query.with_for_update(of=BrowserRecord)
        record = await db.scalar(query)
        if record is None:
            raise ApplicationError("BROWSER_TASK_NOT_FOUND", "浏览器任务不存在、已离开对话或已过期", 404)
        return record

    async def get(self, scope: ResourceScope, identifier: UUID) -> BrowserTaskView:
        """重新打开对话时读取本人之前的任务结果。"""
        async with self.browser.factory() as db:
            return self._view(await self._get(db, scope, identifier))

    async def select_mode(self, scope: ResourceScope, identifier: UUID, mode: BrowserMode) -> BrowserTaskView:
        """在现有任务上记录用户选择，避免重复点击重开不同会话。"""
        async with self.browser.factory.begin() as db:
            record = await self._get(db, scope, identifier, active=True, lock=True)
            view = self._view(record)
            if view.mode is not None and view.mode != mode and (
                view.cloud_session_id is not None or record.payload.get("workflow_step", 1) > 1
                or view.dispatched or record.payload.get("bsk_session")
            ):
                raise ApplicationError("BROWSER_TASK_MODE_SELECTED", "此任务已选择执行位置", 409)
            if view.status == "completed" or (view.browserskill and view.mode == mode == "local"):
                return view
            if not (view.local_enabled if mode == "local" else view.cloud_enabled):
                raise ApplicationError("BROWSER_DISABLED", "此执行方式暂未配置", 409)
            if not view.url and mode == "cloud":
                raise ApplicationError("BROWSER_TARGET_REQUIRED", "请先提供需要在云端打开的网址", 422)
            payload = dict(record.payload)
            if mode == "cloud":
                for key in (
                    "browserskill", "bsk_device", "confirm_action", "bsk_candidates", "tab_choices", "bsk_choice",
                ):
                    payload.pop(key, None)
            elif (self.browser.settings.browserskill_enabled and view.url and view.operation != "fill_preview"
                  and view.mode != "local" and (device := await device_for(db, scope))):
                payload.update(routing(device, None, payload.get("automatic_target_confirmed", False)))
            record.payload = {**payload, "mode": mode,
                              "status": "waiting_device" if mode == "local" else "waiting_cloud",
                              "message": "", "blocker": None}
            view = self._view(record)
        return await self.execute_cloud(scope, identifier) if mode == "cloud" else view

    async def retry_device_task(self, scope: ResourceScope, identifier: UUID) -> BrowserTaskView:
        """用户明确续接时才让已暂停的任务重新等待自动执行。"""
        async with self.browser.factory.begin() as db:
            record = await self._get(db, scope, identifier, active=True, lock=True)
            payload = record.payload
            if payload.get("browserskill"):
                raise ApplicationError("BROWSER_DEVICE_MISMATCH", "请通过 BrowserSkill 任务卡继续。", 409)
            if not payload.get("automatic_target_confirmed"):
                raise ApplicationError("BROWSER_TASK_CONFIRM_PAGE", "请先打开目标网页后从扩展继续", 409)
            if payload.get("status") != "waiting_device" or (
                payload.get("automatic_device_id") and not payload.get("automatic_deferred")
            ):
                raise ApplicationError("BROWSER_TASK_NOT_READY", "这项任务还在执行或已完成", 409)
            record.payload = {**payload, "automatic_device_id": None, "automatic_deferred": False,
                              "message": "", "blocker": None}
            return self._view(record)

    async def execute_cloud(
        self, scope: ResourceScope, identifier: UUID, *, before_card: bool = False, automatic: bool = False,
    ) -> BrowserTaskView:
        """保留同一会话供用户登录，重试时复用已完成的结果。"""
        async with self.browser.factory.begin() as db:
            record = await self._get(db, scope, identifier, active=not before_card, lock=True)
            view = self._view(record)
            if view.status == "completed":
                return view
            if view.mode != "cloud" or view.status != "waiting_cloud":
                raise ApplicationError("BROWSER_TASK_NOT_READY", "该任务尚未选择远端执行", 409)
            if automatic and (view.blocker != "login_required" or view.cloud_session_id is None):
                return view
            payload = record.payload
            try:
                session_id = view.cloud_session_id
                if session_id is None:
                    cloud = await self.browser.open_task_cloud(scope, view.url, payload["columns"])
                    session_id = cloud.id
                    payload = {**payload, "cloud_session_id": str(session_id)}
                    if payload.get("workflow_step", 1) > 1:
                        # 新标签页没有原筛选状态，先观测，再由 Agent 选择合法控件。
                        payload["observe_after_reopen"] = True
                        payload["data_epoch"] = payload.get("data_epoch", 0) + 1
                observe_again = bool(payload.get("observe_after_reopen"))
                if view.blocker == "login_required":
                    await self.browser.check_task_cloud_ready(
                        scope, session_id, initial=payload.get("workflow_step", 1) == 1 or observe_again,
                    )
                result: BrowserTaskResult
                if view.operation == "read":
                    result = await self.browser.read_cloud(scope, session_id)
                elif view.operation == "overview":
                    overview = await self.browser.overview_cloud(scope, session_id)
                    if _tab_key(overview.url) != _tab_key(view.url):
                        raise ApplicationError("BROWSER_WRONG_PAGE", "云端浏览器已离开任务指定页面", 409)
                    result = overview.model_copy(update={"url": page_url(overview.url, redact=True)})
                elif view.operation == "workflow":
                    action = (BrowserPageAction.model_validate(payload["action"])
                              if payload.get("action") and not observe_again else None)
                    result = await self.browser.workflow_cloud(
                        scope, session_id, action, initial=payload.get("workflow_step") == 1 or observe_again,
                        step_id=record.id, table_focus=payload.get("table_focus", []),
                    )
                    if observe_again and payload.get("action"):
                        result = result.model_copy(update={"step_issue": "control_changed"})
                else:
                    fields = BrowserTaskArgs.model_validate({
                        name: payload[name] for name in ("url", "operation", "columns", "fields")
                    }).fields
                    result = await self.browser.preview_cloud(scope, session_id, fields)
                payload = {**payload, "status": "completed", "result": result.model_dump(mode="json"),
                           "message": "", "blocker": None, "completed_at": _now().isoformat()}
            except ApplicationError as exc:
                blocker = {
                    "BROWSER_LOGIN_REQUIRED": "login_required",
                    "BROWSER_PERMISSION_DENIED": "permission_denied",
                }.get(exc.code, "page_unavailable")
                # 登录回跳期间继续验证会话，避免页面加载中断自动续跑。
                if view.blocker == "login_required" and exc.code == "BROWSER_PAGE_NOT_READY":
                    blocker = "login_required"
                payload = {**payload, "message": exc.message, "blocker": blocker}
                if exc.code in {"BROWSER_NOT_FOUND", "BROWSER_SESSION_GONE"}:
                    payload["cloud_session_id"] = None
            record.payload = payload
            return self._view(record)

    @staticmethod
    def _device_view(record: BrowserRecord) -> BrowserDeviceView:
        """记录安装配对状态时省略设备凭据。"""
        return BrowserDeviceView(id=record.id, name=record.payload["name"], expires_at=record.expires_at)

    async def devices(self, scope: ResourceScope) -> list[BrowserDeviceView]:
        """展示当前账号及空间的有效扩展配对。"""
        async with self.browser.factory() as db:
            account = await db.get(User, scope.user_id)
            if account is None:
                return []
            devices = list(await db.scalars(_owned(scope, "device").where(
                BrowserRecord.payload["session_version"].as_integer() == account.session_version,
            ).order_by(BrowserRecord.created_at.desc()).limit(_DEVICE_LIMIT)))
            if self.browser.settings.browserskill_enabled:
                devices[:0] = list(await db.scalars(_owned(scope, "bsk_device").where(
                    BrowserRecord.payload["session_version"].as_integer() == account.session_version,
                ).order_by(BrowserRecord.created_at.desc()).limit(_DEVICE_LIMIT)))
            return [self._device_view(row) for row in devices]

    async def device_status(self, token: str) -> BrowserDeviceView:
        """扩展自行核对当前凭据是否仍有效。"""
        async with self.browser.factory() as db:
            return self._device_view(await self.browser.authorized_device(db, token))

    async def device_tasks(
        self, token: str, url: str, *, overview_supported: bool = False, workflow_supported: bool = False,
    ) -> list[BrowserDeviceTask]:
        """用户打开扩展时仅交付匹配其当前标签页的待办。"""
        target = _tab_key(url)
        async with self.browser.factory() as db:
            device = await self.browser.authorized_device(db, token)
            scope = ResourceScope(device.user_id, device.workspace_id)
            await self._require_workspace(db, scope)
            query = _active_task(_owned(scope, "task")).where(
                BrowserRecord.payload["status"].astext == "waiting_device",
                BrowserRecord.payload["browserskill"].as_boolean().is_not(True),
            )
            if not overview_supported:
                query = query.where(BrowserRecord.payload["operation"].astext != "overview")
            if not workflow_supported:
                query = query.where(BrowserRecord.payload["operation"].astext != "workflow")
            records = await db.scalars(query.order_by(BrowserRecord.created_at.desc()).limit(_TASK_SCAN_LIMIT))
            return [
                self._device_task(row, url)
                for row in records if (
                    not row.payload["url"] and workflow_supported
                    or row.payload["url"] and _tab_key(row.payload["url"]) == target
                )
            ]

    @staticmethod
    def _device_task(record: BrowserRecord, url: str) -> BrowserDeviceTask:
        """下发固定步骤、链路编号和任务目标，方便扩展复用标签页。"""
        payload = record.payload
        return BrowserDeviceTask(
            id=record.id, url=url, operation=payload["operation"], columns=payload["columns"], fields=payload["fields"],
            action=payload.get("action"), workflow_id=payload.get("workflow_id"),
            workflow_step=payload.get("workflow_step"), table_focus=payload.get("table_focus", []),
        )

    async def claim_device_task(
        self, token: str, identifier: UUID, *, overview_supported: bool = False,
        workflow_supported: bool = False, resume_login: bool = False, bind_url: str | None = None,
    ) -> BrowserDeviceTask:
        """自动领取只绑定一个已配对设备、活跃问答和用户明确给出的页面。"""
        async with self.browser.factory.begin() as db:
            device = await self.browser.authorized_device(db, token)
            scope = ResourceScope(device.user_id, device.workspace_id)
            record = await self._get(db, scope, identifier, active=True, lock=True)
            payload = record.payload
            claimed_device = payload.get("automatic_device_id")
            if payload.get("browserskill"):
                raise ApplicationError("BROWSER_DEVICE_MISMATCH", "任务已绑定 BrowserSkill。", 409)
            if payload.get("status") != "waiting_device" or (claimed_device and not (
                resume_login and claimed_device == str(device.id)
                and payload.get("blocker") == "login_required" and payload.get("automatic_deferred")
            )):
                raise ApplicationError("BROWSER_TASK_NOT_READY", "这个浏览器任务已领取或不再等候本机", 409)
            if payload.get("workflow_device_id") not in (None, str(device.id)):
                raise ApplicationError("BROWSER_TASK_WRONG_DEVICE", "请在执行上一环节的已配对浏览器继续", 409)
            if payload["operation"] == "overview" and not overview_supported:
                raise ApplicationError("BROWSER_EXTENSION_UPGRADE_REQUIRED", "请更新序列浏览器扩展后重试", 409)
            if payload["operation"] == "workflow" and not workflow_supported:
                raise ApplicationError("BROWSER_EXTENSION_UPGRADE_REQUIRED", "请更新序列浏览器扩展后重试", 409)
            if bind_url is not None and payload["operation"] == "workflow" and (
                not payload["url"] or _tab_key(payload["url"]) == _tab_key(bind_url)
            ):
                # 扩展弹窗的明确选择才把用户当前页面绑定到未指定网址的任务。
                payload = {**payload, "url": page_url(bind_url), "automatic_target_confirmed": True}
            if payload.get("automatic_target_confirmed"):
                record.payload = {**payload, "automatic_device_id": str(device.id), "automatic_deferred": False,
                                  "message": "", "blocker": None}
                return self._device_task(record, payload["url"])
            # 先提交卡片提示，让用户知道需要确认这次任务的目标页面。
            record.payload = {**payload, "message": "请先打开任务所列的目标网页，再从扩展继续任务。"}
        raise ApplicationError("BROWSER_TASK_CONFIRM_PAGE", "确认目标网页后再继续", 409)

    async def defer_device_task(self, token: str, identifier: UUID, body: BrowserTaskDefer) -> BrowserTaskView:
        """本机需要登录或页面未就绪时保留任务，交给用户处理。"""
        async with self.browser.factory.begin() as db:
            device = await self.browser.authorized_device(db, token)
            scope = ResourceScope(device.user_id, device.workspace_id)
            record = await self._get(db, scope, identifier, active=True, lock=True)
            payload = record.payload
            if payload.get("status") != "waiting_device" or payload.get("automatic_device_id") != str(device.id):
                raise ApplicationError("BROWSER_TASK_NOT_READY", "此设备没有可续接的浏览器任务", 409)
            blocker = "page_unavailable"
            if body.reason == "login_required":
                blocker = body.reason
                message = "目标网站需要登录。请在本机浏览器的任务标签页完成登录。"
            elif body.reason == "permission_denied":
                blocker = body.reason
                message = "当前站点账号没有权限读取此页面。"
            elif body.reason == "navigation":
                message = "任务标签页已跳转。请核对当前页面后继续。"
            elif payload["operation"] == "overview":
                message = "页面暂未显示可读内容。请确认登录或加载完成，再从扩展继续。"
            else:
                message = "页面暂未找到指定列或表单。请核对页面内容后从扩展继续这项任务。"
            record.payload = {**payload, "message": message, "blocker": blocker, "automatic_deferred": True}
            return self._view(record)

    async def save_device_result(self, token: str, identifier: UUID, result: BrowserTaskResult) -> BrowserTaskView:
        """校验设备归属、页面及计划，重复上传同一结果保持幂等。"""
        async with self.browser.factory.begin() as db:
            device = await self.browser.authorized_device(db, token)
            scope = ResourceScope(device.user_id, device.workspace_id)
            record = await self._get(db, scope, identifier, active=True, lock=True)
            payload = record.payload
            workflow = payload.get("operation") == "workflow"
            expected_page = (
                bool(payload["url"]) and page_origin(result.url) == page_origin(payload["url"]) if workflow
                else _tab_key(result.url) == _tab_key(payload["url"])
            )
            if payload.get("browserskill") or payload.get("mode") != "local" or not expected_page or (workflow and
                    payload.get("automatic_device_id") != str(device.id)):
                raise ApplicationError("BROWSER_WRONG_PAGE", "当前标签页与问答任务不匹配", 409)
            if record.payload.get("status") == "completed":
                return self._view(record)
            if payload.get("status") != "waiting_device":
                raise ApplicationError("BROWSER_TASK_NOT_READY", "当前浏览器任务未就绪", 409)
            read_matches = isinstance(result, BrowserSnapshot) and result.columns == payload["columns"]
            fields_match = isinstance(result, BrowserFormPreview) and [
                field.model_dump() for field in result.fields
            ] == payload["fields"]
            result_matches = {
                "read": read_matches, "fill_preview": fields_match, "overview": isinstance(result, BrowserPageOverview),
                "workflow": isinstance(result, BrowserWorkflowState),
            }
            if not result_matches[payload["operation"]]:
                raise ApplicationError("BROWSER_TASK_RESULT_MISMATCH", "执行结果与问答要求的字段不一致", 422)
            saved = result.model_dump(mode="json")
            saved["url"] = page_url(result.url, redact=True)
            record.payload = {**payload, "status": "completed", "result": saved, "message": "", "blocker": None,
                              "completed_at": _now().isoformat()}
            return self._view(record)
