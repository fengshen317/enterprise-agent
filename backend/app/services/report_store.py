"""在当前身份和聊天上下文内读取报表、附件及浏览器表格。"""

import json
from collections import defaultdict
from dataclasses import dataclass
from uuid import UUID

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import Integer, Select, String, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.errors import ApplicationError
from app.models.agent import WorkspaceToolPolicy
from app.models.browser import BrowserRecord
from app.models.conversation import ChatAttachment, ChatReport, Message, Run
from app.schemas.auth import ResourceScope
from app.schemas.browser import page_url
from app.schemas.browser_task import BROWSER_TASK_TOOL, BrowserWorkflowTable
from app.schemas.chat import ChatAttachmentView
from app.schemas.report import ReportData, ReportRef, ReportView
from app.services.browser_read import _owned
from app.services.materials import owned_attachments

TABULAR_FORMATS = {
    "text/csv": "csv",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
}
MAX_SOURCE_BYTES = 16 * 1024**2
INVENTORY_LIMIT = 12
BROWSER_TABLES = TypeAdapter(list[BrowserWorkflowTable])


@dataclass(frozen=True)
class AnalysisInput:
    """沙箱本次可读取的已授权数据。"""

    label: str
    extension: str
    data: bytes


@dataclass(frozen=True)
class BrowserAnalysisSource:
    """只保留完成读数中的表格与脱敏来源。"""

    id: UUID
    url: str
    tables: list[BrowserWorkflowTable]

    @property
    def label(self) -> str:
        """在目录和生成报表的来源列表中使用同一名称。"""
        return f"浏览器表格（{self.url}）"


def _browser_sources(
    scope: ResourceScope, run: Run, identifier: UUID | None = None
) -> Select[tuple[UUID, str, object]]:
    """读取同一任务、每个已完成浏览器流程最后一组查询条件对应的读数。"""
    # 重试会复用原输入序号，实际助手消息的序号仍能准确区分步骤先后。
    latest_sequence = select(Message.sequence).where(Message.run_id == run.id).correlate(None).scalar_subquery()
    payload = BrowserRecord.payload
    result = payload["result"]
    workflow = func.coalesce(payload["workflow_id"].astext, cast(BrowserRecord.id, String))
    epoch = cast(func.coalesce(payload["data_epoch"].astext, "0"), Integer)
    visible = (
        _owned(scope, "task")
        .with_only_columns(
            BrowserRecord.id, result["url"].astext.label("url"), result["tables"].label("tables"),
            result["step_issue"].astext.label("step_issue"), Message.sequence, BrowserRecord.created_at,
            epoch.label("epoch"),
            func.max(epoch).over(partition_by=workflow).label("latest_epoch"),
        )
        .join(Run, payload["run_id"].astext == cast(Run.id, String))
        .join(Message, Message.run_id == Run.id)
        .where(
            Run.work_id == run.work_id,
            Run.conversation_id == run.conversation_id,
            Message.sequence <= latest_sequence,
            payload["conversation_id"].astext == str(run.conversation_id),
            payload["operation"].astext == "workflow",
            payload["status"].astext == "completed",
            ~select(WorkspaceToolPolicy.workspace_id).where(
                WorkspaceToolPolicy.workspace_id == scope.workspace_id,
                WorkspaceToolPolicy.tool_key == BROWSER_TASK_TOOL,
                WorkspaceToolPolicy.enabled.is_(False),
            ).exists(),
        )
        .subquery()
    )
    # 在全体合格记录中先确定当前筛选条件，再按 ID 取表格，避免单独引用上一组读数。
    query = select(visible.c.id, visible.c.url, visible.c.tables).where(
        visible.c.epoch == visible.c.latest_epoch, visible.c.tables[0].is_not(None), visible.c.step_issue.is_(None),
    )
    if identifier is not None:
        return query.where(visible.c.id == identifier)
    return query.order_by(visible.c.sequence.desc(), visible.c.created_at.desc(), visible.c.id).limit(INVENTORY_LIMIT)


def _browser_source(identifier: UUID, url: str, tables: object) -> BrowserAnalysisSource | None:
    """在进入分析器前复核已保存的格式并移除 URL 查询参数和片段。"""
    if not isinstance(url, str):
        return None
    try:
        validated = BROWSER_TABLES.validate_python(tables)
        redacted_url = page_url(url, redact=True)
    except (ApplicationError, ValidationError):
        return None
    return BrowserAnalysisSource(identifier, redacted_url, validated) if validated else None


async def _load_browser_input(
    session: AsyncSession, scope: ResourceScope, run: Run, identifier: UUID
) -> AnalysisInput | None:
    """读取指定浏览器记录并按报表工具约定序列化。"""
    if run.work_id is None:
        return None
    row = (await session.execute(_browser_sources(scope, run, identifier))).one_or_none()
    if row is None or (source := _browser_source(*row)) is None:
        return None
    payload = {
        "source": {"id": str(source.id), "url": source.url},
        "tables": [table.model_dump(mode="json") for table in source.tables],
    }
    return AnalysisInput(source.label, "json", json.dumps(payload, ensure_ascii=False).encode())


async def report_refs(session: AsyncSession, message_ids: list[UUID]) -> dict[UUID, list[ReportRef]]:
    """批量读取直接附着的报表，以及恢复时复用的同任务报表。"""
    grouped: dict[UUID, list[ReportRef]] = defaultdict(list)
    if not message_ids:
        return grouped
    direct = select(ChatReport.message_id, ChatReport.id, ChatReport.title, ChatReport.created_at).where(
        ChatReport.message_id.in_(message_ids)
    )
    reply, resumed, failed = aliased(Message), aliased(Run), aliased(Run)
    reused = (
        select(reply.id, ChatReport.id, ChatReport.title, ChatReport.created_at)
        .select_from(reply)
        .join(resumed, resumed.id == reply.run_id)
        .join(ChatReport, resumed.clarification_context["work_report_id"].astext == cast(ChatReport.id, String))
        .join(Message, Message.id == ChatReport.message_id)
        .join(failed, failed.id == Message.run_id)
        .where(
            reply.id.in_(message_ids),
            failed.status == "failed",
            failed.conversation_id == resumed.conversation_id,
            failed.work_id == resumed.work_id,
            Message.sequence < reply.sequence,
        )
    )
    records = await session.execute(direct.union_all(reused).order_by("created_at", "id"))
    for message_id, report_id, title, _ in records:
        grouped[message_id].append(ReportRef(id=report_id, title=title))
    return grouped


async def read_report(
    session: AsyncSession, conversation_id: UUID, report_id: UUID, run: Run | None = None
) -> ChatReport:
    """读取调用方已鉴权的对话中的报表，执行时限制在当前输入之前。"""
    query = (
        select(ChatReport)
        .join(Message, Message.id == ChatReport.message_id)
        .where(
            ChatReport.id == report_id,
            Message.conversation_id == conversation_id,
        )
    )
    if run is not None:
        query = query.where(Message.sequence <= run.input_sequence + 1)
    report = await session.scalar(query)
    if report is None:
        raise ApplicationError("REPORT_NOT_FOUND", "未找到此对话中的报表", 404)
    return report


def report_view(row: ChatReport) -> ReportView:
    """只公开前端需要的报表数据和计算代码。"""
    return ReportView.model_validate({**row.data, "id": row.id, "source_files": row.source_files, "code": row.code})


async def source_inventory(session: AsyncSession, scope: ResourceScope, run: Run) -> dict[str, object]:
    """列出授权文件、报表和任务读数，保留原始行供沙箱按编号读取。"""
    user_messages = await session.scalars(
        select(Message)
        .where(
            Message.conversation_id == run.conversation_id,
            Message.sequence <= run.input_sequence,
            Message.role == "user",
            Message.attachments != [],
        )
        .order_by(Message.sequence.desc())
        .limit(INVENTORY_LIMIT)
    )
    files: dict[UUID, dict[str, object]] = {}
    for message in user_messages:
        for attachment in message.attachments:
            view = ChatAttachmentView.model_validate(attachment)
            extension = TABULAR_FORMATS.get(view.media_type)
            if extension and len(files) < INVENTORY_LIMIT:
                files.setdefault(view.id, {"id": str(view.id), "name": view.filename, "format": extension})
    reports = await session.execute(
        select(ChatReport.id, ChatReport.title)
        .join(Message, Message.id == ChatReport.message_id)
        .where(
            Message.conversation_id == run.conversation_id,
            Message.sequence <= run.input_sequence + 1,
        )
        .order_by(Message.sequence.desc(), ChatReport.created_at.desc(), ChatReport.id)
        .limit(INVENTORY_LIMIT)
    )
    browser_sources = []
    if run.work_id is not None:
        browser_rows = await session.execute(_browser_sources(scope, run))
        for row in browser_rows:
            if (source := _browser_source(*row)) is not None:
                browser_sources.append({
                    "id": str(source.id), "name": source.label, "format": "json",
                    "tables": [{"columns": table.columns, "rows_read": len(table.rows), "truncated": table.truncated}
                               for table in source.tables],
                })
    return {
        "files": list(files.values()),
        "reports": [{"id": str(identifier), "name": title, "format": "json"} for identifier, title in reports],
        "browser_sources": browser_sources,
    }


async def load_inputs(
    session: AsyncSession, scope: ResourceScope, run: Run, identifiers: list[UUID]
) -> list[AnalysisInput]:
    """以请求顺序读取当轮可访问的数据，禁止按模型指定路径取文件。"""
    inputs: list[AnalysisInput] = []
    size = 0
    for identifier in identifiers:
        reference = (
            select(Message.id)
            .where(
                Message.conversation_id == run.conversation_id,
                Message.sequence <= run.input_sequence,
                Message.role == "user",
                Message.attachments.contains([{"id": str(identifier)}]),
            )
            .exists()
        )
        file = await session.scalar(owned_attachments(scope).where(ChatAttachment.id == identifier, reference))
        if file is None:
            source = await _load_browser_input(session, scope, run, identifier)
            if source is None:
                report = await read_report(session, run.conversation_id, identifier, run)
                data = ReportData.model_validate(report.data).model_dump_json().encode()
                source = AnalysisInput(report.title, "json", data)
        else:
            extension = TABULAR_FORMATS.get(file.media_type)
            if extension is None:
                raise ApplicationError("REPORT_UNSUPPORTED_FILE", "数据分析支持 CSV 和 Excel（.xlsx）", 422)
            source = AnalysisInput(file.filename, extension, file.data)
        size += len(source.data)
        if size > MAX_SOURCE_BYTES:
            raise ApplicationError("REPORT_INPUT_TOO_LARGE", "每次分析的输入合计最多 16 MiB", 422)
        inputs.append(source)
    return inputs
