"""本地问答 HTTP 与 SSE 接口。"""

import asyncio
from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from app.agents.provider import DeepSeekProvider
from app.api.auth import ScopeDependency, auth_service, request_session_token
from app.api.materials import attachment_response
from app.core.errors import ApplicationError
from app.models.conversation import Run
from app.schemas.approval import ApprovalDecisionInput, ApprovalView, RunTrace
from app.schemas.auth import ResourceScope
from app.schemas.chat import (
    ComposerOptions,
    ComposerSelection,
    ContextUsage,
    ConversationAgentInput,
    ConversationCreate,
    ConversationStatus,
    ConversationView,
    MessagePage,
    RunCreate,
    RunSnapshot,
)
from app.schemas.chat_work import WorkRetry, WorkView
from app.schemas.report import ReportView
from app.schemas.tools import ToolCallView
from app.services.agents import AgentService
from app.services.approvals import ApprovalService
from app.services.chat_attachments import PreparedAttachment, parse_attachment_run
from app.services.chat_runtime import ChatRuntime
from app.services.chat_store import ACTIVE
from app.services.chat_work import list_work
from app.services.composer_resources import available_resources
from app.services.context_builder import assemble_history, summarize_history
from app.services.materials import material_namespace
from app.services.tools import list_tool_calls

router = APIRouter(prefix="/api", tags=["问答"])
SSE_POLL_SECONDS = 0.25
HEARTBEAT_POLLS = 40


async def get_runtime(request: Request) -> ChatRuntime:
    """仅问答请求触发执行器初始化，健康检查不依赖业务表。

    Args:
        request: 当前请求。

    Returns:
        当前应用的生成管理器。
    """
    runtime: ChatRuntime = request.app.state.chat_runtime
    await runtime.ensure_ready()
    return runtime


RuntimeDependency = Annotated[ChatRuntime, Depends(get_runtime)]


def agent_service(request: Request) -> AgentService:
    """获取 Agent 配置服务。

    Args:
        request: 当前请求。

    Returns:
        Agent 服务。

    Raises:
        ApplicationError: 工作台未启用。
    """
    executor: AgentService | None = request.app.state.agent_service
    if executor is None:
        raise ApplicationError("AGENT_DISABLED", "Agent 工作台未启用", 503)
    return executor


def approval_service(request: Request) -> ApprovalService:
    """获取审批服务。

    Args:
        request: 当前请求。

    Returns:
        审批服务。

    Raises:
        ApplicationError: 审批未启用。
    """
    executor: ApprovalService | None = request.app.state.approval_service
    if executor is None:
        raise ApplicationError("APPROVAL_DISABLED", "写操作审批未启用", 503)
    return executor


@router.get("/chat/composer-options")
async def composer_options(
    scope: ScopeDependency, runtime: RuntimeDependency, agent_profile_id: UUID | None = None,
) -> ComposerOptions:
    """返回当前身份、智能体可实际装配的技能和连接器。

    Args:
        scope: 已认证用户和当前工作空间。
        runtime: 应用问答运行时。
        agent_profile_id: 草稿所选智能体，留空时使用内置助手。

    Returns:
        经过权限过滤的选项和业务上下文预算。
    """
    assembly = await runtime.assembler.assemble(scope, agent_profile_id)
    async with runtime.database.session_factory() as session:
        resources = await available_resources(session, scope, assembly, runtime.settings)
    return resources.options(
        runtime.settings.model_context_characters, knowledge_available=runtime.knowledge_service is not None,
    )


@router.get("/conversations/{conversation_id}/context")
async def context_usage(conversation_id: UUID, scope: ScopeDependency, runtime: RuntimeDependency) -> ContextUsage:
    """统计下一轮会携带的业务上下文。

    Args:
        conversation_id: 当前对话标识。
        scope: 已认证用户和当前工作空间。
        runtime: 应用问答运行时。

    Returns:
        服务端字符用量、预算和最近提交的模型选择。
    """
    conversation, messages, latest = await runtime.store.conversation_context(scope, conversation_id)
    history = assemble_history(conversation.summary, [(item.role, item.content) for item in messages])
    selection = ComposerSelection.model_validate((latest.agent_snapshot or {}).get("selection", {})) if latest else None
    return ContextUsage(
        characters=sum(len(text) for _, text in history), capacity=runtime.settings.model_context_characters,
        can_compress=bool(messages and latest and latest.status not in ACTIVE),
        summary_version=conversation.summary_version, model=selection.model if selection else None,
        agent_profile_id=conversation.agent_profile_id,
    )


@router.post("/conversations/{conversation_id}/context/compress")
async def compress_context(
    conversation_id: UUID, scope: ScopeDependency, runtime: RuntimeDependency, body: ComposerSelection,
) -> ContextUsage:
    """使用本次选择的模型压缩所有尚未进入摘要的成功回合。

    Args:
        conversation_id: 当前对话标识。
        scope: 已认证用户和当前工作空间。
        runtime: 应用问答运行时。
        body: 用于压缩的模型选择。

    Returns:
        更新后的上下文状态。
    """
    conversation, messages, latest = await runtime.store.conversation_context(
        scope, conversation_id, for_compression=True,
    )
    if latest and latest.status in ACTIVE:
        raise ApplicationError("RUN_IN_PROGRESS", "生成期间不能压缩上下文", 409)
    if messages:
        provider = runtime.provider
        settings = runtime.settings
        if body.model or isinstance(provider, DeepSeekProvider):
            settings = await runtime.config_service.settings_for_user(scope.user_id, base=settings, model=body.model)
        if isinstance(provider, DeepSeekProvider):
            provider = DeepSeekProvider(settings)
        try:
            async with asyncio.timeout(settings.model_timeout_seconds):
                history = [(item.role, item.content) for item in messages]
                summary = await summarize_history(provider, settings, conversation.summary, history)
        except TimeoutError as exc:
            raise ApplicationError("CONTEXT_COMPRESSION_TIMEOUT", "压缩超时，请重试", 504) from exc
        await runtime.store.save_manual_summary(
            scope, conversation, messages[-1].sequence, summary, settings.active_llm_model,
        )
    return await context_usage(conversation_id, scope, runtime)


@router.post("/conversations", response_model=ConversationView, status_code=201)
async def create_conversation(
    body: ConversationCreate, request: Request, scope: ScopeDependency, runtime: RuntimeDependency
) -> ConversationView:
    """创建空对话。

    Args:
        body: 标题。
        runtime: 应用执行器。

    Returns:
        新建对话。
    """
    if body.agent_profile_id is not None:
        await agent_service(request).ensure_usable_scope(scope, body.agent_profile_id)
    return await runtime.store.create_conversation(body.title, scope, body.agent_profile_id, body.project_id)


@router.post("/conversations/{conversation_id}/agent", response_model=ConversationView)
async def switch_conversation_agent(
    conversation_id: UUID,
    body: ConversationAgentInput,
    request: Request,
    scope: ScopeDependency,
    runtime: RuntimeDependency,
) -> ConversationView:
    """切换对话使用的 Agent；生成中拒绝切换。

    Args:
        conversation_id: 对话标识。
        body: 目标 Agent；NULL 表示内置助手。
        request: 当前请求。
        scope: 已验证用户和空间。
        runtime: 应用执行器。

    Returns:
        更新后的对话。
    """
    await auth_service(request).conversation(scope, conversation_id)
    return await agent_service(request).switch_conversation_agent(scope, conversation_id, body.agent_profile_id)


@router.get("/conversations", response_model=list[ConversationView])
async def conversations(
    scope: ScopeDependency,
    runtime: RuntimeDependency,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    status: ConversationStatus | None = None,
) -> list[ConversationView]:
    """读取对话列表。

    Args:
        scope: 当前用户与工作空间。
        runtime: 应用执行器。
        offset: 筛选后的偏移量。
        limit: 最大数量。
        status: 限定对话状态，未指定时兼容原有全量查询。

    Returns:
        按最近更新时间递减的对话。
    """
    return await runtime.store.list_conversations(offset, limit, scope, status=status)


@router.get("/conversations/{conversation_id}/messages", response_model=MessagePage)
async def messages(
    conversation_id: UUID,
    request: Request,
    scope: ScopeDependency,
    runtime: RuntimeDependency,
    response: Response,
    after_sequence: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> MessagePage:
    """读取保存的消息并发现当前运行。

    Args:
        conversation_id: 对话标识。
        runtime: 应用执行器。
        after_sequence: 起始消息游标。
        limit: 页面大小。

    Returns:
        消息页。
    """
    await auth_service(request).conversation(scope, conversation_id)
    response.headers["Cache-Control"] = "private, no-store"
    return await runtime.store.messages(conversation_id, after_sequence, limit, scope)


@router.post("/conversations/{conversation_id}/runs", response_model=RunSnapshot, status_code=202)
async def create_run(
    conversation_id: UUID, body: RunCreate, request: Request, scope: ScopeDependency, runtime: RuntimeDependency
) -> RunSnapshot:
    """提交问题，事务成功后启动独立生成。

    Args:
        conversation_id: 对话标识。
        body: 问题与幂等键。
        request: HTTP 关联上下文。
        runtime: 应用执行器。

    Returns:
        可用于查询或订阅的运行快照。
    """
    await auth_service(request).conversation(scope, conversation_id)
    return await _submit_run(request, runtime, conversation_id, body, scope)


@router.post("/conversations/{conversation_id}/runs/attachments", response_model=RunSnapshot, status_code=202)
async def create_attachment_run(
    conversation_id: UUID, request: Request, scope: ScopeDependency, runtime: RuntimeDependency,
) -> RunSnapshot:
    """上传与发送一次完成，只有成功创建对应消息才保存附件。"""
    await auth_service(request).conversation(scope, conversation_id)
    body, files = await parse_attachment_run(request, material_namespace(scope))
    return await _submit_run(request, runtime, conversation_id, body, scope, files)


async def _submit_run(
    request: Request, runtime: ChatRuntime, conversation_id: UUID, body: RunCreate,
    scope: ResourceScope, uploads: list[PreparedAttachment] | None = None,
) -> RunSnapshot:
    """复用原有幂等、SSE 和诊断流程，事务提交后再生成。"""
    snapshot = await runtime.create_run(conversation_id, body, scope, uploads=uploads, web_memory=True)
    if snapshot.run.status == "pending":
        request.state.diagnostic_run_id = snapshot.run.id
        runtime.schedule(snapshot.run.id, request.state.request_id)
    return snapshot


@router.get("/conversations/{conversation_id}/work", response_model=list[WorkView])
async def conversation_work(
    conversation_id: UUID, scope: ScopeDependency, runtime: RuntimeDependency,
) -> list[WorkView]:
    """获取该对话内的问答任务与已提交的执行步骤。"""
    async with runtime.database.session_factory() as session:
        return await list_work(session, scope, conversation_id)


@router.get("/chat-work/pending", response_model=list[WorkView])
async def pending_work(scope: ScopeDependency, runtime: RuntimeDependency) -> list[WorkView]:
    """列出当前用户仍可操作的登录、补充与失败续跑。"""
    async with runtime.database.session_factory() as session:
        return await list_work(session, scope)


@router.post("/chat-work/{work_id}/retry", response_model=RunSnapshot, status_code=202)
async def retry_work(
    work_id: UUID, body: WorkRetry, request: Request, scope: ScopeDependency, runtime: RuntimeDependency,
) -> RunSnapshot:
    """从已提交回执重新启动未完成部分。"""
    snapshot = await runtime.store.retry_work(scope, work_id, body.run_id)
    if snapshot.run.status == "pending":
        runtime.schedule(snapshot.run.id, request.state.request_id)
    return snapshot


@router.get("/conversations/{conversation_id}/attachments/{attachment_id}/file")
async def attachment_file(
    conversation_id: UUID, attachment_id: UUID, scope: ScopeDependency, runtime: RuntimeDependency,
    download: bool = False,
) -> Response:
    """只对经验证的栅格图片开放内联预览，其余文件始终下载。"""
    return attachment_response(await runtime.store.attachment(scope, conversation_id, attachment_id), download)


@router.get("/conversations/{conversation_id}/reports/{report_id}", response_model=ReportView)
async def conversation_report(
    conversation_id: UUID,
    report_id: UUID,
    scope: ScopeDependency,
    runtime: RuntimeDependency,
    response: Response,
) -> ReportView:
    """从当前对话读取含私有源数据的报表。"""
    response.headers["Cache-Control"] = "no-store"
    return await runtime.store.report(scope, conversation_id, report_id)


@router.get("/runs/{run_id}", response_model=RunSnapshot)
async def run_snapshot(
    run_id: UUID, request: Request, scope: ScopeDependency, runtime: RuntimeDependency, response: Response,
) -> RunSnapshot:
    """查询运行的权威状态与持久化正文。

    Args:
        run_id: 运行标识。
        runtime: 应用执行器。

    Returns:
        运行快照。
    """
    await auth_service(request).run(scope, run_id)
    response.headers["Cache-Control"] = "private, no-store"
    return await runtime.snapshot(run_id, scope)


@router.post("/runs/{run_id}/cancel", response_model=RunSnapshot)
async def cancel_run(run_id: UUID, request: Request, scope: ScopeDependency, runtime: RuntimeDependency) -> RunSnapshot:
    """停止生成，终态请求可安全重复。

    Args:
        run_id: 运行标识。
        runtime: 应用执行器。

    Returns:
        收敛后的快照。
    """
    await auth_service(request).run(scope, run_id)
    await runtime.store.cancel(run_id)
    await runtime.cancel(run_id)
    return await runtime.snapshot(run_id, scope)


@router.get("/runs/{run_id}/events")
async def events(
    run_id: UUID, request: Request, scope: ScopeDependency, runtime: RuntimeDependency
) -> StreamingResponse:
    """流式发布完整快照，断线重连不会重复拼接文本。

    Args:
        run_id: 运行标识。
        request: 用于检查客户端断开。
        runtime: 应用执行器。

    Returns:
        无缓存的 SSE 响应。
    """
    await auth_service(request).run(scope, run_id)
    # 在发送 HTTP 响应头之前验证资源存在，避免把 404 藏在 200 的流中。
    await runtime.store.snapshot(run_id)

    async def stream() -> AsyncIterator[str]:
        """每轮查询后立即释放会话，不占用数据库事务等待。

        Yields:
            快照、终态或心跳帧。
        """
        previous, polls = "", 0
        while not await request.is_disconnected():
            try:
                identity = await auth_service(request).authenticate(request_session_token(request))
                fresh = await auth_service(request).scope(identity, scope.workspace_id)
                await auth_service(request).run(fresh, run_id)
            except ApplicationError:
                yield 'event: access_revoked\ndata: {"code":"ACCESS_REVOKED"}\n\n'
                return
            snapshot = await runtime.snapshot(run_id, fresh)
            payload = snapshot.model_dump_json()
            terminal = snapshot.run.status not in ACTIVE
            if payload != previous or terminal:
                name = snapshot.run.status if terminal else "snapshot"
                yield f"event: {name}\ndata: {payload}\n\n"
                previous = payload
            if terminal:
                return
            polls += 1
            if polls % HEARTBEAT_POLLS == 0:
                yield ": heartbeat\n\n"
            await asyncio.sleep(SSE_POLL_SECONDS)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/runs/{run_id}/tool-calls", response_model=list[ToolCallView])
async def tool_calls(
    run_id: UUID, request: Request, scope: ScopeDependency, runtime: RuntimeDependency
) -> list[ToolCallView]:
    """只向运行所有者返回工具执行依据。

    Args:
        run_id: 当前运行。
        request: 可信认证上下文。
        scope: 已验证用户和空间。
        runtime: 应用执行器。

    Returns:
        工具调用安全记录。
    """
    await auth_service(request).run(scope, run_id)
    return await list_tool_calls(
        runtime.database.session_factory, run_id, scope,
        legacy_enabled=request.app.state.settings.knowledge_legacy_enabled,
    )


@router.get("/runs/{run_id}/approvals", response_model=list[ApprovalView])
async def run_approvals(run_id: UUID, request: Request, scope: ScopeDependency) -> list[ApprovalView]:
    """读取当前运行的审批链。"""
    await auth_service(request).run(scope, run_id)
    return await approval_service(request).list_for_run(scope, run_id)


@router.post("/runs/{run_id}/approvals/{approval_id}/decide", response_model=ApprovalView)
async def decide_approval(
    run_id: UUID,
    approval_id: UUID,
    body: ApprovalDecisionInput,
    request: Request,
    scope: ScopeDependency,
) -> ApprovalView:
    """批准或拒绝一次写操作；只有运行所有者可以决策。"""
    await auth_service(request).run(scope, run_id)
    return await approval_service(request).decide(scope, run_id, approval_id, body.decision, body.comment)


@router.get("/runs/{run_id}/trace", response_model=RunTrace)
async def run_trace(run_id: UUID, request: Request, scope: ScopeDependency, runtime: RuntimeDependency) -> RunTrace:
    """读取一次运行的脱敏轨迹，仅运行所有者可访问。"""
    await auth_service(request).run(scope, run_id)
    async with runtime.database.session_factory() as session:
        run = await session.scalar(select(Run).where(Run.id == run_id))
        snapshot = dict(run.agent_snapshot) if run is not None and isinstance(run.agent_snapshot, dict) else {}
        # 轨迹只披露交给模型的版本引用，不暴露排队候选和主动排除的条目。
        snapshot.pop("memory_candidates", None)
        snapshot.pop("memory_choice", None)
    calls = await list_tool_calls(runtime.database.session_factory, run_id, scope)
    approvals = await approval_service(request).list_for_run(scope, run_id)
    return RunTrace(
        run_id=run_id,
        agent_snapshot=snapshot,
        tool_calls=[item.model_dump(mode="json") for item in calls],
        approvals=approvals,
    )
