"""基于已提交的问答与浏览器回执生成任务视图。"""

from collections import defaultdict
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.errors import ApplicationError
from app.models.agent import WorkspaceToolPolicy
from app.models.approval import Approval
from app.models.browser import BrowserRecord
from app.models.conversation import ChatReport, Conversation, Message, Run
from app.models.tool_call import ToolCall
from app.schemas.auth import ResourceScope
from app.schemas.browser import page_url
from app.schemas.browser_task import BROWSER_TASK_TOOL
from app.schemas.chat_work import StepStatus, WorkFact, WorkStatus, WorkStep, WorkView
from app.services.auth import owned_conversations, require_membership
from app.services.browser_read import _owned

WORK_LIST_LIMIT = 20
FILTER_LABELS = ("日期", "时间", "工序", "班次", "车间", "产线", "工厂", "基地", "设备", "date", "shift")
PERMISSION_ERRORS = {"ACCESS_REVOKED", "TOOL_NOT_ALLOWED", "COMPOSER_RESOURCE_UNAVAILABLE"}
BROWSER_LABELS = {"overview": "读取网页概览", "read": "读取查询结果", "workflow": "观察日报页面",
                  "fill_preview": "检查表单字段"}
MODE_LABELS = {"cloud": "云端浏览器", "local": "本机浏览器"}
REPLY_STATES: dict[str, StepStatus] = {"completed": "completed", "failed": "failed", "cancelled": "cancelled"}


def _fact(label: str, value: object) -> WorkFact | None:
    """仅显示有限长度的标量，避免原始网页数据或凭据进入待办摘要。"""
    if isinstance(value, str) and value.strip():
        return WorkFact(label=label[:60], value=value.strip()[:120])
    return None


def _browser_facts(payload: dict[str, object], result: dict[str, object], include_samples: bool) -> list[WorkFact]:
    """把请求动作与页面实际回传的筛选条件区别展示。"""
    facts: list[WorkFact] = []
    mode = str(payload.get("mode"))
    if mode in MODE_LABELS:
        facts.append(WorkFact(label="执行端", value=MODE_LABELS[mode]))
    action = payload.get("action")
    if isinstance(action, dict) and action.get("kind") == "filter":
        label = str(action.get("label") or "")
        if any(keyword in label.lower() for keyword in FILTER_LABELS):
            if fact := _fact(f"请求 · {label}", action.get("value")):
                facts.append(fact)
    controls = result.get("controls")
    signals = payload.get("page_signals")
    if recovery := _fact("恢复", payload.get("recovery")):
        facts.append(recovery)
    if isinstance(signals, dict):
        pager = signals.get("pager")
        if isinstance(pager, dict) and pager.get("number"):
            facts.append(WorkFact(label="分页", value=f"第 {pager['number']} 页 · 共 {pager['total']} 条"))
        selected = signals.get("selections")
        if isinstance(selected, dict):
            for key, value in selected.items():
                if fact := _fact(f"筛选 · {key}", value):
                    facts.append(fact)
    if isinstance(signals, dict) and isinstance(signals.get("dates"), dict):
        for key, value in signals["dates"].items():
            if fact := _fact(f"页面 · {key}", value):
                facts.append(fact)
    if isinstance(controls, list):
        for control in controls:
            if isinstance(control, dict) and control.get("kind") == "filter":
                label = str(control.get("label") or "")
                if any(keyword in label.lower() for keyword in FILTER_LABELS):
                    if fact := _fact(f"页面 · {label}", control.get("value")):
                        facts.append(fact)
    tables = result.get("tables")
    headers = result.get("table_headers")
    if isinstance(tables, list) and tables:
        data_rows = [table["rows"] for table in tables
                     if isinstance(table, dict) and isinstance(table.get("rows"), list)]
        rows = sum(len(items) for items in data_rows)
        facts.append(WorkFact(label="可见结果", value=f"{len(tables)} 组数据 · {rows} 行"))
        headers = [table.get("columns", []) for table in tables if isinstance(table, dict)]
    elif isinstance(single_rows := result.get("rows"), list):
        facts.append(WorkFact(label="可见结果", value=f"{len(single_rows)} 行"))
        headers = [result.get("columns", [])]
        data_rows = [single_rows]
    else:
        data_rows = []
    truncated = result.get("truncated") is True or (
        isinstance(tables, list) and any(isinstance(table, dict) and table.get("truncated") is True for table in tables)
    )
    if truncated:
        facts.insert(0, WorkFact(label="覆盖范围", value="当前读取达到返回上限"))
    if isinstance(headers, list):
        column_names = list(dict.fromkeys(col for table in headers if isinstance(table, list)
                                          for col in table if isinstance(col, str)))
        if column_names:
            facts.append(WorkFact(label="表头", value="、".join(column_names)[:160]))
    facts = facts[:8]
    if include_samples:
        sample_rows = [row for items in data_rows for row in items if isinstance(row, list)][:2]
        for row in sample_rows:
            sample = " · ".join(value for value in row[:6] if isinstance(value, str))[:160]
            if sample:
                facts.append(WorkFact(label="已读示例", value=sample))
    return facts


def _browser_step(record: BrowserRecord, owner: Run, include_samples: bool) -> WorkStep:
    """只从已保存的浏览器记录展示执行步骤。"""
    payload = record.payload
    result = payload.get("result") or {}
    action = payload.get("action") or {}
    title = BROWSER_LABELS.get(str(payload.get("operation")), "读取网页")
    if payload.get("agent_phase") == "observe":
        title = "观察查询页面"
    elif payload.get("agent_phase") == "jump":
        title = f"跳到第 {action.get('value')} 页"
    elif action.get("kind") == "click":
        title = f"点击「{action.get('label', '')}」"
    elif action.get("kind") == "filter":
        title = f"设置「{action.get('label', '')}」"
    status: StepStatus = "waiting"
    reason = payload.get("message") or None
    if payload.get("status") == "completed":
        status = "completed"
        if result.get("step_issue"):
            status, reason = "failed", "执行器未能确认该动作，请按最新页面状态继续"
    elif payload.get("status") == "cancelled" or owner.status == "cancelled":
        status = "cancelled"
    elif owner.status == "failed" or payload.get("blocker") in {"permission_denied", "page_unavailable"}:
        status, reason = "failed", reason or owner.error_message
    elif owner.status == "running" and not reason:
        status = "running"
    source_url = result.get("url") or payload.get("url")
    return WorkStep(id=str(record.id), title=title, status=status, detail=result.get("title"),
                    source_url=page_url(source_url, redact=True) if source_url else None,
                    facts=_browser_facts(payload, result, include_samples), reason=reason, started_at=record.created_at,
                    finished_at=payload.get("completed_at"))


def _work_state(
    run: Run, reply: Message, is_latest: bool, browser: BrowserRecord | None, approved: bool, browser_enabled: bool,
) -> tuple[WorkStatus, str | None]:
    """仅把仍可操作的最新卡片加入待办。"""
    card = reply.clarification or {}
    if run.status == "failed":
        if not is_latest or approved or run.error_code in PERMISSION_ERRORS:
            return "blocked", run.error_message
        return "retryable", run.error_message
    if run.status == "cancelled" or card.get("status") == "dismissed":
        return "cancelled", None
    if run.status in {"pending", "running"}:
        return "running", None
    if card.get("status") != "pending":
        return "completed", None
    if not is_latest:
        return "blocked", "此询问已离开当前任务"
    if not card.get("browser_task_id"):
        return "waiting_input", str(card.get("reason") or card.get("question") or "需要补充信息")
    if not browser_enabled:
        return "blocked", "当前空间已停用浏览器任务"
    if browser is None:
        return "blocked", "原浏览器任务已过期"
    payload = browser.payload
    if payload.get("status") == "completed":
        return "waiting_browser", "浏览器结果已保存，打开原对话继续"
    if payload.get("blocker") == "permission_denied":
        return "blocked", "站点账号无权查看页面"
    if payload.get("blocker") == "login_required":
        return "waiting_login", str(payload.get("message") or "请在浏览器中登录站点")
    return "waiting_browser", str(payload.get("message") or "请打开浏览器任务卡继续")


def _reply_step(run: Run, reply: Message) -> WorkStep | None:
    """不把候选计划误标为完成，只描述已提交的询问或这一轮执行。"""
    card = reply.clarification or {}
    if card.get("browser_task_id"):
        return None
    if card:
        status: StepStatus = "waiting" if card.get("status") == "pending" else (
            "completed" if card.get("status") == "answered" else "cancelled"
        )
        selected = card.get("selected_options")
        options = "、".join(value for value in selected if isinstance(value, str)) if isinstance(selected, list) else ""
        facts = [WorkFact(label="已选", value=options[:160])] if options else []
        return WorkStep(
            id=f"reply-{run.id}", title="确认查询信息", status=status, detail=str(card.get("question") or ""),
            reason=str(card.get("reason") or "") or None, facts=facts, started_at=run.started_at or run.created_at,
            finished_at=reply.updated_at if status != "waiting" else None,
        )
    status = REPLY_STATES.get(run.status, "running")
    return WorkStep(id=f"reply-{run.id}", title="整理与交付", status=status,
                    reason=run.error_message, started_at=run.started_at or run.created_at, finished_at=run.finished_at)


async def list_work(
    session: AsyncSession, scope: ResourceScope, conversation_id: UUID | None = None,
) -> list[WorkView]:
    """批量读取工作空间本人的任务，新卡片与历史步骤共用原始业务记录。"""
    await require_membership(session, scope)
    conversations = owned_conversations(scope).with_only_columns(Conversation.id).where(
        Conversation.status == "active"
    )
    if conversation_id is not None:
        conversations = conversations.where(Conversation.id == conversation_id)
        if await session.scalar(conversations) is None:
            raise ApplicationError("CONVERSATION_NOT_FOUND", "对话不存在", 404)
    latest = select(Run.id).where(Run.conversation_id.in_(conversations), Run.work_id.is_not(None)).distinct(
        Run.work_id
    ).order_by(Run.work_id, Run.created_at.desc(), Run.id.desc())
    query = select(Run, Message, Conversation.next_message_sequence).join(Message, Message.run_id == Run.id).join(
        Conversation, Conversation.id == Run.conversation_id
    ).where(Run.id.in_(latest))
    if conversation_id is None:
        query = query.where(Message.sequence == Conversation.next_message_sequence - 1, or_(
            Run.status == "failed", Message.clarification["status"].astext == "pending",
        ))
    current = (await session.execute(query.order_by(Run.created_at.desc(), Run.id.desc())
                                     .limit(WORK_LIST_LIMIT))).all()
    work_ids = [run.work_id for run, _, _ in current if run.work_id is not None]
    if not work_ids:
        return []
    history = (await session.execute(select(Run, Message)
        .join(Message, Message.run_id == Run.id).where(Run.work_id.in_(work_ids),
              Run.conversation_id.in_(conversations)).order_by(Message.sequence))).all()
    run_ids = [run.id for run, _ in history]
    browsers = list(await session.scalars(_owned(scope, "task").where(
        BrowserRecord.payload["run_id"].astext.in_([str(value) for value in run_ids]),
    ).order_by(BrowserRecord.created_at, BrowserRecord.id)))
    reports = (await session.execute(select(ChatReport.id, ChatReport.title, ChatReport.created_at, Message.run_id)
        .join(Message, Message.id == ChatReport.message_id).where(Message.run_id.in_(run_ids))
        .order_by(ChatReport.created_at))).all()
    analysis_calls = list(await session.scalars(select(ToolCall).where(
        ToolCall.run_id.in_(run_ids), ToolCall.tool_name == "run_python_analysis",
        ToolCall.status.in_(("running", "failed", "cancelled")),
    ).order_by(ToolCall.created_at)))
    approvals = set(await session.scalars(select(Run.work_id).join(Approval, Approval.run_id == Run.id)
                                         .where(Run.id.in_(run_ids)).distinct()))
    browser_enabled = await session.scalar(select(WorkspaceToolPolicy.enabled).where(
        WorkspaceToolPolicy.workspace_id == scope.workspace_id, WorkspaceToolPolicy.tool_key == BROWSER_TASK_TOOL,
    )) is not False
    root = aliased(Run)
    title_rows = (await session.execute(select(root.id, Message.content)
                  .join(Message, (Message.conversation_id == root.conversation_id)
                        & (Message.sequence == root.input_sequence) & (Message.role == "user"))
                  .where(root.id.in_(work_ids), root.conversation_id.in_(conversations)))).all()
    titles = {identifier: content for identifier, content in title_rows}
    by_run: dict[str, list[BrowserRecord]] = defaultdict(list)
    for item in browsers:
        by_run[item.payload["run_id"]].append(item)
    steps: dict[UUID | None, list[WorkStep]] = defaultdict(list)
    for run, reply in history:
        if browser_enabled:
            for record in by_run[str(run.id)]:
                steps[run.work_id].append(_browser_step(record, run, conversation_id is not None))
        if step := _reply_step(run, reply):
            if browser_enabled and by_run[str(run.id)] and by_run[str(run.id)][-1].payload.get("agent_phase"):
                # 一个问答内的浏览器操作先于交付，按最后一次回执排列。
                step = step.model_copy(update={"started_at": by_run[str(run.id)][-1].created_at})
            steps[run.work_id].append(step)
    work_by_run = {run.id: run.work_id for run, _ in history}
    for report_id, title, created_at, owner_id in reports:
        steps[work_by_run[owner_id]].append(WorkStep(id=str(report_id), title="生成报表",
                                                    status="completed", detail=title, finished_at=created_at))
    for call in analysis_calls:
        steps[work_by_run[call.run_id]].append(WorkStep(
            id=str(call.id), title="计算并生成报表", status=REPLY_STATES.get(call.status, "running"),
            reason=f"报表执行失败（{call.error_code}）" if call.status == "failed" and call.error_code else None,
            started_at=call.created_at, finished_at=call.finished_at,
        ))
    views = []
    for run, reply, next_sequence in current:
        assert run.work_id is not None
        browser = by_run[str(run.id)][-1] if by_run[str(run.id)] else None
        status, reason = _work_state(run, reply, reply.sequence == next_sequence - 1, browser,
                                     run.work_id in approvals, browser_enabled)
        if conversation_id is None and status not in {"waiting_login", "waiting_input", "waiting_browser", "retryable"}:
            continue
        views.append(WorkView(id=run.work_id, conversation_id=run.conversation_id, run_id=run.id,
                              title=titles.get(run.work_id, "问答任务")[:100], status=status, reason=reason,
                              updated_at=max(reply.updated_at, browser.created_at) if browser else reply.updated_at,
                              steps=sorted(steps[run.work_id], key=lambda step: step.started_at or step.finished_at
                                           or run.created_at)))
    return views
