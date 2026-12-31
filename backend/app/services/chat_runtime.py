"""本机单进程生成管理，浏览器断开不取消运行。"""

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, tzinfo
from time import monotonic
from typing import TYPE_CHECKING
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from app.agents.browser_agent import run_browser_query
from app.agents.llm import vision_model
from app.agents.provider import DeepSeekProvider, PrefetchedToolResult, StreamProvider
from app.capabilities.registry import ToolRegistry, build_default_registry
from app.core.config import Settings
from app.core.database import Database
from app.core.errors import ApplicationError
from app.models.conversation import Run
from app.models.tool_call import ToolCall
from app.schemas.auth import ResourceScope
from app.schemas.browser_task import BROWSER_CONNECTOR_KEY, BROWSER_TASK_TOOL
from app.schemas.chat import BrowserTaskClarification, ClarificationRequest, ComposerSelection, RunCreate, RunSnapshot
from app.schemas.knowledge import KnowledgeSearchArgs
from app.schemas.system_log import Outcome
from app.services import chat_memory
from app.services.agent_assembler import AgentAssembler
from app.services.browser_read import BrowserReadService
from app.services.browserskill_tasks import finish_workflow
from app.services.chat_agent import ChatAgentExecutor
from app.services.chat_attachments import PreparedAttachment
from app.services.chat_store import ACTIVE, ChatStore
from app.services.config_service import ConfigService
from app.services.context_builder import ContextBuilder
from app.services.controlled_answer import ControlledAnswer, answer_controlled
from app.services.knowledge import KnowledgeService
from app.services.knowledge_native import overview_topic
from app.services.knowledge_text import citation_excerpt
from app.services.system_logs import emit_system_log, system_log_context
from app.services.tool_budget import effective_tool_limit

if TYPE_CHECKING:
    from app.services.approvals import ApprovalService
    from app.services.schedule_store import ScheduleStore
    from app.services.system_logs import SystemLogRecorder

logger = logging.getLogger(__name__)
EXECUTOR_LOCK = 782341912
FLUSH_INTERVAL = 0.15
FLUSH_CHARACTERS = 256
SCHEDULE_EDIT_TOOLS = {"update_scheduled_task", "set_scheduled_task_enabled"}
SCHEDULE_EDIT_REQUEST = re.compile(
    r"(?:修改|更新|调整|改到|改成|开启|启用|关闭|停用|设置).{0,30}(?:定时|任务|调度|推送)"
    r"|(?:定时|任务|调度|推送).{0,30}(?:修改|更新|调整|改到|改成|开启|启用|关闭|停用|设置)"
)
SCHEDULE_SUCCESS_CLAIM = re.compile(
    r"(?:定时任务|任务|推送).{0,80}(?:已成功|成功|已生效)"
    r"|(?:已成功|成功|已生效).{0,80}(?:定时任务|任务|推送)"
)
KNOWLEDGE_SOURCE_CLAIM = re.compile(
    r"(?:本次|本轮|刚才).{0,24}(?:检索到|查到|找到|附带).{0,16}知识库"
    r"|(?:根据|引用).{0,20}知识库"
)
RSS_TOOL = "rss__recent"
RSS_DIGEST_ARGUMENTS = re.compile(r"\bhours\s*=\s*(\d{1,3})\s*[,，]\s*limit\s*=\s*(\d{1,2})\b")
RSS_RETRYABLE_ERRORS = {"CONNECTOR_NETWORK_ERROR", "TOOL_TIMEOUT", "CONNECTOR_UPSTREAM_ERROR"}
RSS_MAX_ATTEMPTS = 2


def scheduled_rss_arguments(query: str, *, scheduled: bool) -> dict[str, object] | None:
    """识别明确要求仅根据本轮 RSS 数据生成简报的定时任务。

    Args:
        query: 定时任务指令或普通用户问题。
        scheduled: 当前运行是否由定时任务发起。

    Returns:
        明确给出的读取范围；其他任务仍由原有 Agent 自主执行。
    """
    if not scheduled or RSS_TOOL not in query or "简报" not in query or "仅根据本次工具结果" not in query:
        return None
    # 关键词过滤与无日期条目属于自定义查询，保留模型原有的参数选择能力。
    if re.search(r"\b(?:query|include_undated)\s*=", query):
        return None
    match = RSS_DIGEST_ARGUMENTS.search(query)
    if match is None:
        return None
    return {"hours": int(match[1]), "limit": int(match[2])}


async def fetch_scheduled_rss(executor: ChatAgentExecutor, arguments: dict[str, object]) -> PrefetchedToolResult:
    """先取得本轮真实 RSS 数据，瞬时网络故障时在已有配额内重试一次。

    Args:
        executor: 当前运行的授权工具执行器。
        arguments: 任务指令明确指定的时间窗口和返回上限。

    Returns:
        已完成的工具调用及其数据回执。
    """
    spec = executor.assembly.tool_map.get(RSS_TOOL)
    if spec is None or spec.risk != "read" or spec.approval != "never":
        raise ApplicationError("RSS_TOOL_UNAVAILABLE", "当前 Agent 无法直接读取 RSS，请检查订阅插件及工具权限", 422)
    attempts = min(RSS_MAX_ATTEMPTS, effective_tool_limit(spec, executor.settings),
                   executor.settings.tool_total_calls_per_run)
    for attempt in range(attempts):
        raw = await executor.invoke(RSS_TOOL, arguments)
        result = json.loads(raw)
        if result["ok"]:
            return PrefetchedToolResult(RSS_TOOL, arguments, result["audit_id"], raw)
        code = result["error_code"]
        if code not in RSS_RETRYABLE_ERRORS or attempt + 1 == attempts:
            reason = result.get("error_message") or (
                "订阅请求超时" if code == "TOOL_TIMEOUT" else "请检查订阅插件及执行过程"
            )
            raise ApplicationError(code, f"RSS 订阅读取失败，简报未生成。{reason}", 502)
    raise ApplicationError("TOOL_CALL_LIMIT", "本轮 RSS 读取配额不足，简报未生成", 422)


def required_run_evidence(query: str, answer: str, *, scheduled: bool) -> set[str]:
    """从本轮任务要求及模型肯定表述中提取必须核对的工具证据。

    Args:
        query: 本轮用户输入或定时任务指令。
        answer: 模型生成的正文。
        scheduled: 是否为定时任务运行。

    Returns:
        需要在本轮确认的证据类型。
    """
    required: set[str] = set()
    if scheduled and RSS_TOOL in query:
        required.add(RSS_TOOL)
    if SCHEDULE_EDIT_REQUEST.search(query) and SCHEDULE_SUCCESS_CLAIM.search(answer[:500]):
        required.add("schedule_edit")
    if KNOWLEDGE_SOURCE_CLAIM.search(answer):
        required.add("search_knowledge_base")
    return required


def missing_run_evidence(required: set[str], completed_tools: set[str]) -> tuple[str, str] | None:
    """优先返回会造成虚假简报或虚假操作回执的缺失证据。

    Args:
        required: 该回答必须具备的证据类型。
        completed_tools: 当前运行成功完成的工具名。

    Returns:
        安全错误码与提示，证据齐全时为空。
    """
    if RSS_TOOL in required and RSS_TOOL not in completed_tools:
        return "RSS_SOURCE_NOT_VERIFIED", "本轮未成功读取 RSS 订阅，简报未生成，请查看执行过程"
    if "schedule_edit" in required and not completed_tools.intersection(SCHEDULE_EDIT_TOOLS):
        return "SCHEDULE_CHANGE_NOT_VERIFIED", "本轮没有成功修改任务，原配置未由本轮变更，请核对任务详情"
    if "search_knowledge_base" in required and "search_knowledge_base" not in completed_tools:
        return "KNOWLEDGE_SOURCE_NOT_VERIFIED", "本轮未成功检索知识库，不能将历史资料作为当前检索结果"
    return None


AUTO_CONTROLLED_MIN_SIMILARITY = 0.65
CONTROLLED_QUERY_MARKERS = ("报告", "文件", "文档", "知识库", "资料", "制度", "规程", "手册", "SOP", "PDF")


class ChatRuntime:
    """管理生成任务引用、进程排他锁与退出清理。"""

    def __init__(
        self,
        database: Database,
        settings: Settings,
        provider: StreamProvider,
        knowledge_service: KnowledgeService | None = None,
        registry: ToolRegistry | None = None,
        *,
        schedule_store: "ScheduleStore | None" = None,
        approval_service: "ApprovalService | None" = None,
        log_recorder: "SystemLogRecorder | None" = None,
        config_service: ConfigService | None = None,
    ) -> None:
        """绑定当前应用资源。

        Args:
            database: 应用连接池。
            settings: 运行限制配置。
            provider: 可替换的流式模型。
            knowledge_service: 可选知识库服务，注入到工具执行器。
            registry: 内置工具目录；为空时按当前依赖构造。
            schedule_store: 共享定时任务存储，用于写工具。
            approval_service: 写操作审批服务。
            log_recorder: 应用的诊断记录器，测试和独立运行可省略。
            config_service: 共享配置服务，按账号解析模型并固定连接快照。
        """
        self.database = database
        self.store = ChatStore(database.session_factory)
        self.settings = settings
        self.provider = provider
        self.config_service = config_service or ConfigService(database.session_factory, settings)
        self.knowledge_service = knowledge_service
        self.schedule_store = schedule_store
        self.approval_service = approval_service
        self.log_recorder = log_recorder
        self.registry = registry or build_default_registry(settings, knowledge_service, schedule_store)
        self.assembler = AgentAssembler(database.session_factory, self.registry, settings, knowledge_service)
        self.tasks: dict[UUID, asyncio.Task[None]] = {}
        self._live_content: dict[UUID, str] = {}
        self.lock = asyncio.Lock()
        self.lease: AsyncConnection | None = None
        self.closing = False
        # 渠道等旁路在运行落库后推送结果；监听器失败不能改变问答终态。
        self.on_run_finished: list[Callable[[UUID], Awaitable[None]]] = []

    async def snapshot(self, run_id: UUID, scope: ResourceScope | None = None) -> RunSnapshot:
        """给已鉴权的网页订阅叠加运行中的正文，历史和渠道继续读取已提交数据。"""
        snapshot = await self.store.snapshot(run_id)
        if scope is not None:
            await self.store.redact_controlled(scope, [snapshot.message])
        live = self._live_content.get(run_id)
        if live is not None and snapshot.run.status in ACTIVE:
            return snapshot.model_copy(update={"message": snapshot.message.model_copy(update={"content": live})})
        return snapshot

    async def ensure_ready(self) -> None:
        """首次问答访问获得数据库会话锁并恢复遗留状态。

        Raises:
            ApplicationError: 当前数据库已有另一个问答执行进程。
        """
        async with self.lock:
            if self.closing:
                raise ApplicationError("SERVER_STOPPING", "服务正在退出，请稍后重试", 503)
            if self.lease is not None:
                return
            connection = await self.database.engine.connect()
            try:
                acquired = await connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": EXECUTOR_LOCK})
                await connection.commit()
                if not acquired:
                    raise ApplicationError("SINGLE_PROCESS_REQUIRED", "本地问答仅支持一个后端进程，请停止重复服务", 503)
                await self.recover_schedules()
                await self.store.recover()
                resumed = await self.store.restart_interrupted_work()
                self.lease = connection
                for run_id in resumed:
                    self.schedule(run_id, f"work-recovered-{run_id}")
            except BaseException:
                await connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": EXECUTOR_LOCK})
                await connection.close()
                raise

    async def recover_schedules(self) -> None:
        """在持有进程执行锁后补交批准的任务，并把数据库确认的结果写回原回答。"""
        for run_id, call_id in await self.store.recoverable_schedules():
            try:
                if self.schedule_store is None:
                    raise ApplicationError("SCHEDULE_DISABLED", "定时任务服务不可用", 503)
                view = await self.schedule_store.execute_approved(
                    run_id, call_id, enabled=self.settings.tools_enabled and self.settings.schedule_enabled
                )
            except ApplicationError as exc:
                await self.store.finish(run_id, exc.message, "failed", exc.code, exc.message)
                continue
            # 业务提交后仍可能重启；审计按调用更新，回答按运行终态提交。
            async with self.database.session_factory.begin() as session:
                await session.execute(
                    update(ToolCall)
                    .where(ToolCall.id == call_id, ToolCall.status.in_(("awaiting_approval", "running")))
                    .values(
                        status="completed",
                        error_code=None,
                        finished_at=datetime.now(UTC),
                        result=json.dumps({"schedule_id": str(view.id), "conversation_id": str(view.conversation_id)}),
                    )
                )
            snapshot = await self.store.snapshot(run_id)
            receipt = f"服务恢复后已确认定时任务创建成功。[查看定时任务](/schedules?schedule={view.id})"
            content = (snapshot.message.content.rstrip() + "\n\n" + receipt).strip()
            await self.store.finish(run_id, content, "completed")

    async def create_run(
        self,
        conversation_id: UUID,
        body: RunCreate,
        scope: ResourceScope,
        *,
        uploads: list[PreparedAttachment] | None = None,
        web_memory: bool = False,
    ) -> RunSnapshot:
        """在提交时刻固定 Agent 能力快照，再创建运行。

        Args:
            conversation_id: 目标对话。
            body: 用户问题与幂等键。
            scope: 可信用户和空间。
            uploads: 待跟随用户消息保存的附件。
            web_memory: 工作台手动提问可使用本人明确保存的长期记忆。

        Returns:
            新运行快照。
        """
        if "knowledge_base_id" in body.model_fields_set:
            selection = body.selection.model_copy(update={"knowledge_base_id": body.knowledge_base_id})
            body = body.model_copy(update={"selection": selection})
        agent_snapshot, agent_profile_id = await self.assembler.snapshot_for_conversation(
            scope, conversation_id, body.selection,
            question_id=body.clarification_answer.question_id if body.clarification_answer else None,
        )
        if body.clarification_answer:
            selection = ComposerSelection.model_validate(agent_snapshot.get("selection", {}))
            body = body.model_copy(update={"selection": selection})
        controlled = isinstance(agent_snapshot.get("controlled_knowledge_base_id"), str)
        if controlled and (uploads or body.attachment_ids or len(body.content) > 2000):
            raise ApplicationError(
                "DOCUMENT_CONTROL_QUESTION_INVALID", "受控库提问最多 2000 字，且不能同时附加文件", 422,
            )
        settings = self.settings
        connection = None
        if not controlled and (body.selection.model or isinstance(self.provider, DeepSeekProvider)):
            settings = await self.config_service.settings_for_user(
                scope.user_id, base=self.settings, model=body.selection.model,
            )
        if controlled:
            model_name = self.settings.document_control_model or "受控原文检索"
        elif isinstance(self.provider, DeepSeekProvider):
            DeepSeekProvider(settings).validate()
            connection = await self.config_service.seal_model_connection(settings)
            model_name = settings.active_llm_model
        else:
            self.provider.validate()
            model_name = settings.active_llm_model
        snapshot = await self.store.create_run(
            conversation_id,
            body,
            model_name,
            scope,
            agent_profile_id=agent_profile_id,
            agent_snapshot=agent_snapshot,
            uploads=uploads,
            image_model=vision_model(settings),
            model_connection=connection,
            web_memory=web_memory,
        )
        # 幂等重试可能返回历史终态，仍需按当前文件授权裁剪正文。
        await self.store.redact_controlled(scope, [snapshot.message])
        return snapshot

    def schedule(self, run_id: UUID, request_id: str, *, scheduled: bool = False, text_channel: bool = False) -> None:
        """持有任务强引用，重复请求不会重复启动本进程任务。

        Args:
            run_id: 已提交的运行标识。
            request_id: HTTP 关联标识。
            scheduled: 是否来自定时问答，包括手动触发。
            text_channel: 渠道消息使用可直接回复的文本选项。
        """
        if run_id not in self.tasks:
            task = asyncio.create_task(
                self._execute_scoped(run_id, request_id, scheduled=scheduled, text_channel=text_channel)
            )
            self.tasks[run_id] = task
            task.add_done_callback(lambda completed: self._done(run_id, completed))

    async def _execute_scoped(self, run_id: UUID, request_id: str, *, scheduled: bool, text_channel: bool) -> None:
        """从已提交 Run 的归属绑定后台诊断，避免继承无关请求的空间。

        Args:
            run_id: 已提交的运行标识。
            request_id: 请求编号或后台入口标识。
            scheduled: 是否同步记录定时问答终态。
            text_channel: 是否通过纯文本渠道返回结果。
        """
        workspace_id = await self._diagnostic_workspace(run_id)
        with system_log_context(
            recorder=self.log_recorder,
            workspace_id=workspace_id,
            request_id=request_id,
            run_id=run_id,
        ):
            await self._execute(run_id, request_id, scheduled=scheduled, text_channel=text_channel)

    async def _diagnostic_workspace(self, run_id: UUID) -> UUID | None:
        """诊断查询失败时，仅丢弃空间关联，继续实际问答运行。

        Args:
            run_id: 已提交的运行标识。

        Returns:
            来自实际对话归属的空间标识。
        """
        if self.log_recorder is None:
            return None
        try:
            scope = await self.store.run_scope(run_id)
        except (SQLAlchemyError, OSError, TimeoutError):
            logger.warning("run_diagnostic_scope_unavailable", extra={"run_id": str(run_id)})
            return None
        return scope.workspace_id if scope is not None else None

    def _done(self, run_id: UUID, task: asyncio.Task[None]) -> None:
        """回收任务并消费持久化异常，避免静默丢失错误。

        Args:
            run_id: 运行标识。
            task: 已完成任务。
        """
        self.tasks.pop(run_id, None)
        if not task.cancelled() and task.exception() is not None:
            logger.error(
                "run_persistence_failed", extra={"run_id": str(run_id), "error_type": type(task.exception()).__name__}
            )

    async def _controlled_reply(
        self, run_id: UUID, question: str, assembly_scope: dict[str, object], selected_id: object,
    ) -> str | None:
        """在统一问答内调用受控检索，正文只交给受控模型或原文摘录。

        Args:
            run_id: 当前运行。
            question: 本轮原始问题。
            assembly_scope: 本轮 Agent 的知识库范围。
            selected_id: 显式选中的受控库 ID。

        Returns:
            已完成的受控回答；不属于受控问题时返回空值。
        """
        service = self.knowledge_service
        if service is None or not self.settings.knowledge_enabled:
            if selected_id:
                raise ApplicationError("KNOWLEDGE_DISABLED", "知识库功能未启用", 503)
            return None
        scope = await self.store.run_scope(run_id)
        if scope is None:
            raise ApplicationError("ACCESS_REVOKED", "当前运行身份已失效", 403)
        if isinstance(selected_id, str):
            answer = await answer_controlled(service, scope, question, [UUID(selected_id)])
        else:
            # 自由提问只在用户询问资料时探测受控库，避免普通聊天每轮都生成向量。
            if assembly_scope.get("mode") != "all_readable" or len(question) > 2000:
                return None
            topic = overview_topic(question)
            if not topic and not any(
                marker.casefold() in question.casefold() for marker in CONTROLLED_QUERY_MARKERS
            ):
                return None
            # 仅清理检索用的题名，回答和审计仍使用用户原话。
            search = f"{topic}讲了什么" if topic else question
            try:
                hits = await service.retrieve(scope, KnowledgeSearchArgs(query=search), controlled=True)
            except ApplicationError as exc:
                if exc.code == "KNOWLEDGE_ACCESS_DENIED":
                    return None
                raise
            # 同一条精确命中也可能附带较低的向量分，优先采信完整题名。
            title_key = topic.casefold().replace(" ", "")
            exact = [
                source for source in hits.chunks
                if len(title_key) >= 4
                and title_key in (source.document_name + "\n" + source.content).casefold().replace(" ", "")
            ]
            matched = exact or [
                source for source in hits.chunks
                if (source.similarity is None and not any(
                    isinstance(p, dict) and p.get("partial_match") for p in source.positions
                )) or (source.similarity is not None and source.similarity >= AUTO_CONTROLLED_MIN_SIMILARITY)
            ]
            if not matched:
                return None
            answer = await answer_controlled(service, scope, question, [], sources=matched)
        await self._record_controlled_answer(run_id, question, answer)
        if answer.mode == "extractive":
            return "已检索到以下受控原文；当前未配置受控问答模型，无法据此生成完整概括。\n\n" + answer.answer
        return answer.answer

    async def _record_controlled_answer(self, run_id: UUID, question: str, answer: ControlledAnswer) -> None:
        """把已复核来源放进现有工具时间线，供历史回答按当前权限再次裁剪。

        Args:
            run_id: 当前运行。
            question: 查询文本，仅保留有界审计摘要。
            answer: 已完成权限复核的受控问答。
        """
        sources = [
            {
                "index": index, "document_id": str(source.document_id), "document_name": source.document_name,
                "content": citation_excerpt(source.content, source.positions), "similarity": source.similarity,
                "version_number": source.version_number, "chunk_id": str(source.chunk_id) if source.chunk_id else None,
                "index_run_id": str(source.index_run_id) if source.index_run_id else None,
                "positions": source.positions,
            }
            for index, source in enumerate(answer.sources, 1)
        ]
        summary = {"query": question[:200], "chunks": [
            {"document_id": source["document_id"], "document_name": source["document_name"],
             "similarity": source["similarity"]}
            for source in sources
        ]}
        async with self.database.session_factory.begin() as session:
            session.add(ToolCall(
                run_id=run_id, tool_name="search_knowledge_base", tool_version=1, risk_level="read",
                approval_required=False, is_system=True, budget_reserved=False, status="completed",
                result=json.dumps(summary, ensure_ascii=False), source_chunks=sources, finished_at=datetime.now(UTC),
            ))
            run = await session.get(Run, run_id)
            if run is not None:
                run.agent_snapshot = {**(run.agent_snapshot or {}), "controlled_answer": True,
                                      "controlled_sources": [
                                          {"document_id": str(source.document_id),
                                           "index_run_id": str(source.index_run_id) if source.index_run_id else None}
                                          for source in answer.sources
                                      ]}
            if answer.mode != "no_evidence":
                await session.execute(update(Run).where(Run.id == run_id).values(
                    model=self.settings.document_control_model or "受控原文检索",
                ))

    async def _execute(
        self, run_id: UUID, request_id: str, *, scheduled: bool = False, text_channel: bool = False
    ) -> None:
        """生成、批量保存并将所有可预期退出收敛为终态。

        Args:
            run_id: 当前运行。
            request_id: 发起请求标识。
            scheduled: 是否同步记录定时问答终态。
            text_channel: 是否通过纯文本渠道返回结果。
        """
        content = ""
        clarification: ClarificationRequest | None = None
        claimed = False
        browser_workflow = False
        status, code, error = "completed", None, None
        started = monotonic()
        channel = {"channel": "wechat"} if request_id.startswith("wechat-") else {}
        logger.info("run_started", extra={"run_id": str(run_id), "request_id": request_id})

        def publish_preview(preview: str) -> None:
            """只在内存发布本次尝试，重试时直接替换旧草稿。"""
            self._live_content[run_id] = (content + preview)[: self.settings.model_output_characters]

        async def generate() -> None:
            """生成正文时共享累计内容，取消仍可保留已接收片段。"""
            nonlocal content, claimed, clarification, browser_workflow
            if not await self.store.run_authorized(run_id):
                raise ApplicationError("ACCESS_REVOKED", "资源权限已失效，生成已停止", 403)
            state = await self.store.begin_run(run_id)
            if state is None:
                return
            claimed = True
            browser_workflow = state.browser_workflow_active
            if state.work_report_ready and (report := await self.store.completed_work_report(run_id)):
                content = f"已恢复已生成的《{report.title}》，可在下方查看报表和数据来源。"
                return
            settings = self.settings
            provider = self.provider
            emit_system_log(component="run", event="run_started", outcome="success", details=channel)
            try:
                assembly = await self.assembler.assemble_for_run(run_id)
            except ApplicationError:
                raise
            except Exception as exc:
                logger.warning(
                    "agent_assembly_failed",
                    extra={"run_id": str(run_id), "request_id": request_id, "error_type": type(exc).__name__},
                )
                raise ApplicationError("AGENT_ASSEMBLY_FAILED", "无法加载本次运行的 Agent 能力配置", 500) from exc
            rss_arguments = scheduled_rss_arguments(state.query or "", scheduled=scheduled)
            if state.regenerating:
                rss_arguments = None
            elif state.query and rss_arguments is None:
                controlled_reply = await self._controlled_reply(
                    run_id, state.query, assembly.knowledge_scope,
                    assembly.snapshot.get("controlled_knowledge_base_id"),
                )
                if controlled_reply is not None:
                    content = controlled_reply
                    return
            if isinstance(provider, DeepSeekProvider):
                settings = await self.config_service.settings_for_run(run_id, base=self.settings)
                if rss_arguments is not None and not settings.tools_enabled:
                    raise ApplicationError("RSS_TOOL_UNAVAILABLE", "工具调用已关闭，无法读取 RSS 订阅", 422)
            choice = assembly.snapshot.get("selection")

            async def fallback() -> Settings | None:
                """按需解析，避免正常运行额外读取企业凭据。"""
                return await self.config_service.schedule_fallback(run_id, settings)

            # 重答使用纯文本模型通路，不创建执行器，也不预取网页或触发写操作。
            if isinstance(provider, DeepSeekProvider) and settings.tools_enabled and not state.regenerating:
                executor = ChatAgentExecutor(
                    self.database.session_factory,
                    settings,
                    run_id,
                    self.knowledge_service,
                    assembly=assembly,
                    registry=self.registry,
                    approval_service=self.approval_service,
                    schedule_store=self.schedule_store,
                    interactive=not scheduled,
                    browser_interactive=not text_channel and (
                        not state.browser_result_ready or state.browser_workflow_active
                    ),
                )
                browser_available = BROWSER_TASK_TOOL in executor.assembly.tool_keys and (
                    not isinstance(choice, dict) or not choice.get("connectors")
                    or BROWSER_CONNECTOR_KEY in choice["connectors"]
                )
                if (browser_available and not state.browser_result_ready and not state.browser_workflow_active
                        and not scheduled and not text_channel and not state.images and not rss_arguments):
                    outcome = await run_browser_query(executor, state.query or "")
                    if isinstance(outcome, BrowserTaskClarification):
                        clarification = outcome
                        content = outcome.question
                        return
                    if outcome is not None:
                        content = outcome
                        return
                if state.direct_browser_target and browser_available:
                    # 明确只要求查看一个 URL 时先完成可信工具交接，避免模型跳过调用并猜测执行结果。
                    receipt = json.loads(await executor.invoke(BROWSER_TASK_TOOL, {"url": state.direct_browser_target}))
                    if not receipt["ok"]:
                        raise ApplicationError(
                            receipt["error_code"],
                            receipt.get("error_message", "无法启动网页概览，请检查浏览器连接器"),
                            422,
                        )
                    clarification = BrowserTaskClarification.model_validate(receipt["data"]["clarification"])
                    content = clarification.question
                    return
                prefetched = await fetch_scheduled_rss(executor, rss_arguments) if rss_arguments is not None else None
                provider = DeepSeekProvider(
                    settings, executor, prefetched_tool=prefetched, fallback=fallback if scheduled else None,
                )
            elif isinstance(provider, DeepSeekProvider):
                provider = DeepSeekProvider(settings, assembly=assembly, fallback=fallback if scheduled else None)
            # 构建长对话上下文可能调用模型生成摘要，因此要等能力装配成功。
            if rss_arguments is not None:
                # 简报只需要本轮订阅数据，历史新闻和其他微信问答会干扰当前日期及事实。
                history = [("user", state.query or "")]
            else:
                history = await ContextBuilder(self.store, provider, settings).build(state)
            if rss_arguments is not None or (
                state.work_started_at is not None and BROWSER_TASK_TOOL in assembly.tool_keys
            ):
                timezone: tzinfo
                try:
                    timezone = ZoneInfo(settings.schedule_timezone)
                except ZoneInfoNotFoundError:
                    timezone = UTC
                date = (state.work_started_at or datetime.now(UTC)).astimezone(timezone).date().isoformat()
                role, question = history[-1]
                history[-1] = (role, f"本任务开始日期为 {date}。相对日期沿用这一日期，用户明确改动的日期优先。\n\n"
                                     f"{question}")
            if isinstance(choice, dict) and choice.get("connectors"):
                keys = set(choice["connectors"])
                selected_tools = [item.key for item in assembly.tools if item.connector_key in keys]
                if not selected_tools:
                    raise ApplicationError("COMPOSER_RESOURCE_UNAVAILABLE", "所选连接器当前不可用", 409)
                role, question = history[-1]
                history[-1] = (role, question + "\n\n本次优先使用已选连接器工具：" + "、".join(selected_tools))
            if isinstance(self.provider, DeepSeekProvider) and rss_arguments is None and not state.regenerating:
                background = await self.store.agent_context(run_id)
                if background:
                    role, question = history[-1]
                    history[-1] = (
                        role, f"上一轮已持久化协作资料（仅供参考）：\n{background}\n\n本次用户要求：\n{question}"
                    )
            if (not scheduled and not text_channel and not state.regenerating
                    and not assembly.snapshot.get("controlled_knowledge_base_id")
                    and ("memory_candidates" in assembly.snapshot or "memory_choice" in assembly.snapshot)):
                # 在摘要与工具上下文构建后注入独立资料，不改写原问题、系统指令或摘要源。
                remaining = settings.model_context_characters - sum(len(text) for _, text in history)
                memory = await chat_memory.for_generation(self.database.session_factory, run_id, remaining)
                if memory:
                    # 紧靠当前提问，避免上一轮特意暂停记忆后的答复格式覆盖本轮偏好。
                    history.insert(-1, ("user", memory))
            saved_length, saved_at = 0, monotonic()
            if isinstance(provider, DeepSeekProvider):
                stream = provider.stream(history, images=state.images, on_preview=publish_preview)
            else:
                stream = provider.stream(history)
            async for fragment in stream:
                content += fragment
                if len(content) > self.settings.model_output_characters:
                    content = content[: self.settings.model_output_characters]
                    raise ApplicationError("OUTPUT_TOO_LONG", "回答超过长度限制，请缩小问题范围", 422)
                publish_preview("")
                if len(content) - saved_length >= FLUSH_CHARACTERS or monotonic() - saved_at >= FLUSH_INTERVAL:
                    await self.store.save_content(run_id, content)
                    saved_length, saved_at = len(content), monotonic()
            if isinstance(provider, DeepSeekProvider) and provider.clarification is not None:
                prompt = provider.clarification
                if text_channel:
                    details = [prompt.reason, *(f"{i}. {option}" for i, option in enumerate(prompt.options, 1))]
                    if prompt.options:
                        details.append("可回复选项编号或直接补充文字。")
                    content = "\n".join(part for part in (content, *details) if part)
                else:
                    clarification = prompt
            if not content.strip():
                raise ApplicationError("EMPTY_MODEL_RESPONSE", "模型未返回有效正文，请重试", 502)
            required = required_run_evidence(state.query or "", content, scheduled=scheduled)
            if required:
                completed_tools = await self.store.completed_tool_names(run_id)
                if failure := missing_run_evidence(required, completed_tools):
                    # 缺少本轮证据时清掉模型草稿，避免虚假的简报或操作结果被展示和推送。
                    content = ""
                    raise ApplicationError(failure[0], failure[1], 502)

        tasks: list[asyncio.Task[None]] = []
        try:
            async with asyncio.timeout(self.settings.chat_run_timeout_seconds):
                generation = asyncio.create_task(generate())
                watch = asyncio.create_task(self._watch_access(run_id))
                tasks = [generation, watch]
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                if watch in done:
                    await watch
                await generation
        except asyncio.CancelledError:
            status = "cancelled"
        except TimeoutError:
            status, code, error = "failed", "MODEL_TIMEOUT", "模型生成超时，请重试"
        except ApplicationError as exc:
            status, code, error = "failed", exc.code, exc.message
        except Exception as exc:
            status, code, error = "failed", "MODEL_CALL_FAILED", "模型调用失败，请检查密钥、余额和网络后重试"
            logger.warning(
                "model_call_failed",
                extra={"run_id": str(run_id), "request_id": request_id, "error_type": type(exc).__name__},
            )
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            try:
                await asyncio.gather(*tasks, return_exceptions=True)
            finally:
                self._live_content.pop(run_id, None)
        if self.closing and status == "cancelled" and await self.store.recoverable_schedules(run_id):
            return
        if self.closing and status == "cancelled" and await self.store.work_run_is_linked(run_id):
            status, code, error = "failed", "PROCESS_RESTARTED", "服务重启中断了本步骤，可以从已完成的步骤继续"
        if not claimed and status == "completed":
            return
        if browser_workflow and (status != "completed" or clarification is None):
            # 仍要用户确认下一步时保留标签。释放连接失败不能覆盖已经生成的答案。
            try:
                await finish_workflow(BrowserReadService(self.database.session_factory, self.settings), run_id)
            except (SQLAlchemyError, ApplicationError, ValueError, KeyError):
                logger.warning("browser_release_failed", extra={"run_id": str(run_id)})
        # 终态提交期间保留已确认正文，避免前端先回到旧快照再显示结果。
        publish_preview("")
        try:
            terminal = await self.store.finish(
                run_id, content, status, code, error, clarification=clarification if status == "completed" else None
            )
        finally:
            self._live_content.pop(run_id, None)
        if terminal is not None and self.log_recorder is not None:
            final_status, final_code = terminal
            outcome: Outcome = (
                "success" if final_status == "completed" else "warning" if final_status == "cancelled" else "error"
            )
            duration_ms = round((monotonic() - started) * 1000, 2)
            emit_system_log(
                component="run",
                event="run_finished",
                outcome=outcome,
                error_code=final_code,
                duration_ms=duration_ms,
                details={"run_status": final_status, **channel},
            )
            if scheduled:
                emit_system_log(
                    component="schedule",
                    event="schedule_finished",
                    outcome=outcome,
                    task_execution_id=run_id,
                    error_code=final_code,
                    duration_ms=duration_ms,
                    details={"run_status": final_status},
                )
        await self._emit_finished(run_id)
        logger.info("run_finished", extra={"run_id": str(run_id), "request_id": request_id})

    async def _emit_finished(self, run_id: UUID) -> None:
        """通知已注册的完成监听器；单个监听器失败不影响其他监听器。

        Args:
            run_id: 已写入终态的运行。
        """
        for callback in list(self.on_run_finished):
            try:
                await callback(run_id)
            except Exception:
                logger.warning("run_finished_listener_failed", extra={"run_id": str(run_id)})

    async def _watch_access(self, run_id: UUID) -> None:
        """供应商暂时没有输出时也持续检测账号禁用和成员撤销。

        Args:
            run_id: 当前运行。
        """
        while True:
            if not await self.store.run_authorized(run_id):
                raise ApplicationError("ACCESS_REVOKED", "资源权限已失效，生成已停止", 403)
            await asyncio.sleep(1)

    async def cancel(self, run_id: UUID) -> None:
        """停止生成并处理任务尚未进入协程体的竞态。

        Args:
            run_id: 已记录停止请求的运行。
        """
        task = self.tasks.get(run_id)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        snapshot = await self.store.snapshot(run_id)
        if self.closing and await self.store.recoverable_schedules(run_id):
            return
        if snapshot.run.status in ACTIVE:
            if self.closing and await self.store.work_run_is_linked(run_id):
                terminal = await self.store.finish(run_id, snapshot.message.content, "failed", "PROCESS_RESTARTED",
                                                   "服务重启中断了本步骤，可以从已完成的步骤继续")
            else:
                terminal = await self.store.finish(run_id, snapshot.message.content, "cancelled")
            if terminal is not None and self.log_recorder is not None:
                workspace_id = await self._diagnostic_workspace(run_id)
                with system_log_context(recorder=self.log_recorder, workspace_id=workspace_id, run_id=run_id):
                    emit_system_log(
                        component="run", event="run_finished", outcome="warning", details={"run_status": "cancelled"}
                    )

    async def close(self) -> None:
        """先收敛运行，再释放进程排他锁与连接。"""
        self.closing = True
        for run_id in list(self.tasks):
            await self.cancel(run_id)
        if self.lease is not None:
            await self.lease.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": EXECUTOR_LOCK})
            await self.lease.close()
            self.lease = None
