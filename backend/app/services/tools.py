"""原生工具执行边界；身份由运行归属绑定，模型不能选择身份。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from pydantic import BaseModel, ValidationError
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.capabilities.registry import ToolRegistry, build_default_registry
from app.capabilities.spec import AgentAssembly, ToolContext, ToolSpec
from app.connectors.base import RSS_NON_PUBLIC_ADDRESS, RSS_NON_PUBLIC_MESSAGE, ConnectorError
from app.core.config import Settings
from app.core.errors import ApplicationError
from app.models.agent import WorkspaceToolPolicy
from app.models.conversation import Conversation, Run
from app.models.knowledge import KnowledgeBase, KnowledgeDocument
from app.models.tool_call import ToolCall
from app.schemas.auth import ResourceScope
from app.schemas.browser_task import BROWSER_TASK_TOOL
from app.schemas.chat_agent import PROGRESS_TOOL
from app.schemas.knowledge import KNOWLEDGE_TOOL, KnowledgeSearchArgs
from app.schemas.tools import KnowledgeCitation, RunStatsArgs, RunStatsResult, ToolCallView
from app.services.agent_assembler import AgentAssembler
from app.services.auth import require_membership
from app.services.knowledge import KnowledgeService
from app.services.knowledge_permissions import library_role, library_visible
from app.services.knowledge_text import citation_excerpt
from app.services.read_tools import query_run_stats
from app.services.system_logs import emit_system_log
from app.services.tool_budget import ToolBudgetSnapshot, ToolProgressGuard, effective_tool_limit

if TYPE_CHECKING:
    from app.services.approvals import ApprovalService
    from app.services.schedule_store import ScheduleStore

ACCESS_CODES = ("ACCESS_REVOKED", "WORKSPACE_ACCESS_DENIED", "WORKSPACE_ARCHIVED")
INVALID_ARGUMENTS_CODE = "TOOL_INVALID_ARGUMENTS"
BROWSER_MAX_ARGUMENT_FAILURES = 2
BROWSER_ARGUMENT_HINT = (
    "请检查浏览器任务参数。overview 只需提供 url，read 使用 columns 指定列名，"
    "fill_preview 使用 fields 数组，每项包含 label 和 value。请按所选操作提供字段。"
)
CONNECTOR_ERRORS = {
    RSS_NON_PUBLIC_ADDRESS: ("CONNECTOR_NETWORK_ERROR", RSS_NON_PUBLIC_MESSAGE),
    "not_logged_in": ("CONNECTOR_NOT_LOGGED_IN", "连接器账号未登录，请在连接器页面完成账号授权后重试"),
    "permission_denied": ("CONNECTOR_PERMISSION_DENIED", "连接器账号没有访问权限，请检查账号授权范围"),
    "timeout": ("TOOL_TIMEOUT", "连接器请求超时，请稍后重试"),
    "invalid_output": ("CONNECTOR_INVALID_OUTPUT", "连接器返回格式异常，请检查连接器版本和配置"),
    "command_failed": ("CONNECTOR_COMMAND_FAILED", "连接器命令执行失败，请检查连接器状态和配置"),
    "auth_failed": ("CONNECTOR_NOT_LOGGED_IN", "连接器认证已失效，请在连接器页面完成授权或更新凭证"),
    "network_error": ("CONNECTOR_NETWORK_ERROR", "连接器网络异常，请检查网络后重试"),
    "missing_api_key": ("CONNECTOR_NOT_LOGGED_IN", "连接器缺少 API Key，请在连接器页面配置凭证"),
    "not_configured": ("CONNECTOR_NOT_CONFIGURED", "连接器缺少运行依赖，请联系管理员"),
    "not_found": ("CONNECTOR_RECORD_NOT_FOUND", "来源已失效，请重新搜索"),
    "invalid_arguments": (INVALID_ARGUMENTS_CODE, "请检查工具查询参数"),
    "upstream_error": ("CONNECTOR_UPSTREAM_ERROR", "上游服务未能完成请求"),
    "outcome_unknown": ("CONNECTOR_OUTCOME_UNKNOWN", "未能确认外部执行结果，请先在对应服务核对，再决定是否重试"),
    "approval_target_changed": ("CONNECTOR_APPROVAL_TARGET_CHANGED", "账号绑定或操作目标在审批期间变化，请重新确认"),
    "meeting_unsupported": ("CONNECTOR_MEETING_UNSUPPORTED", "当前仅支持改期或取消普通单次会议"),
    "meeting_not_upcoming": ("CONNECTOR_MEETING_NOT_UPCOMING", "会议须尚未开始，请核对会议状态和时间"),
    "recipient_rejected": ("CONNECTOR_RECIPIENT_REJECTED", "QQ 邮箱拒绝了至少一个收件地址，本次邮件未提交"),
    "message_rejected": ("CONNECTOR_MESSAGE_REJECTED", "QQ 邮箱发信服务器拒绝了本次邮件"),
}
CONNECTOR_PHASES = {
    RSS_NON_PUBLIC_ADDRESS: "transport",
    "invalid_arguments": "request_validation",
    "invalid_output": "response_validation",
    "approval_target_changed": "request_validation",
    "meeting_unsupported": "request_validation",
    "meeting_not_upcoming": "request_validation",
    "outcome_unknown": "transport",
    "recipient_rejected": "upstream",
    "message_rejected": "upstream",
    "not_logged_in": "auth",
    "permission_denied": "auth",
    "auth_failed": "auth",
    "missing_api_key": "auth",
    "timeout": "transport",
    "network_error": "transport",
    "upstream_error": "upstream_business",
}


class ToolExecutor:
    """每次运行独享入口，事务不跨越外部能力调用。"""

    def __init__(
        self,
        factory: async_sessionmaker[AsyncSession],
        settings: Settings,
        run_id: UUID,
        knowledge_service: KnowledgeService | None = None,
        *,
        assembly: AgentAssembly | None = None,
        registry: ToolRegistry | None = None,
        approval_service: ApprovalService | None = None,
        schedule_store: ScheduleStore | None = None,
    ) -> None:
        """绑定不可由模型覆盖的运行与能力装配。

        Args:
            factory: 独立数据库会话工厂。
            settings: 开关、超时和调用次数配置。
            run_id: 服务端创建的当前运行。
            knowledge_service: 可选知识库服务，未启用时为 None。
            assembly: 本次运行的能力快照；为空时使用内置默认 Agent。
            registry: 工具目录；为空时按当前依赖构造。
            approval_service: 写操作审批服务。
            schedule_store: 定时任务存储，供写工具使用。
        """
        self.factory, self.settings, self.run_id = factory, settings, run_id
        self.knowledge_service = knowledge_service
        self.registry = registry or build_default_registry(settings, knowledge_service)
        self.citation_indices: dict[tuple[UUID, str], int] = {}
        self.progress_guard = ToolProgressGuard(settings.tool_no_progress_limit)
        self.approval_service = approval_service
        self.schedule_store = schedule_store
        self.assembly = (
            assembly or AgentAssembler(self.factory, self.registry, settings, knowledge_service).default_assembly()
        )

    async def _scope_row(self, session: AsyncSession) -> tuple[ResourceScope, UUID]:
        """逐次复核运行、成员和空间，并返回对话标识。

        Args:
            session: 当前独立事务。

        Returns:
            可信范围与对话标识。

        Raises:
            ApplicationError: 运行已结束、被取消或权限失效。
        """
        row = (
            await session.execute(
                select(Conversation.id, Conversation.created_by_user_id, Conversation.workspace_id)
                .join(Run, Run.conversation_id == Conversation.id)
                .where(
                    Run.id == self.run_id,
                    Run.status == "running",
                    Run.cancel_requested_at.is_(None),
                    Conversation.status == "active",
                )
            )
        ).one_or_none()
        if row is None or row[1] is None or row[2] is None:
            raise ApplicationError("ACCESS_REVOKED", "当前运行已结束或无工具执行权限", 403)
        scope = ResourceScope(row[1], row[2])
        await require_membership(session, scope, write=True)
        return scope, row[0]

    async def _scope(self, session: AsyncSession) -> ResourceScope:
        """只返回可信范围，兼容现有权限测试。

        Args:
            session: 当前独立事务。

        Returns:
            可信用户和工作空间。
        """
        scope, _ = await self._scope_row(session)
        return scope

    def _call_limit(self, spec: ToolSpec) -> int:
        """按工具类别分配调用额度，同时保留显式的更严格限制。"""
        return effective_tool_limit(spec, self.settings)

    async def _browser_argument_budget_exhausted(self, session: AsyncSession) -> bool:
        """单独限制浏览器的参数纠正次数，给首次错误留一次纠正机会。

        Args:
            session: 当前运行的预算查询会话。

        Returns:
            已达到允许的浏览器参数错误次数时返回 True。
        """
        failures = await session.scalar(
            select(func.count()).select_from(ToolCall).where(
                ToolCall.run_id == self.run_id,
                ToolCall.tool_name == BROWSER_TASK_TOOL,
                ToolCall.budget_reserved.is_(False),
                ToolCall.error_code == INVALID_ARGUMENTS_CODE,
            )
        )
        return (failures or 0) >= BROWSER_MAX_ARGUMENT_FAILURES

    async def budget_snapshot(self, *, reserve_final: bool = False) -> ToolBudgetSnapshot:
        """读取运行共享预算，并在模型额度用尽前停止增加工具任务。"""
        async with self.factory() as session:
            await self._scope(session)
            rows = await session.execute(
                select(ToolCall.tool_name, ToolCall.is_system, func.count().label("call_count"))
                .where(ToolCall.run_id == self.run_id, ToolCall.budget_reserved.is_(True))
                .group_by(ToolCall.tool_name, ToolCall.is_system)
            )
            counts: dict[str, int] = {}
            business_calls = 0
            for name, is_system, count in rows:
                counts[name] = count
                if not is_system:
                    business_calls += count
            browser_arguments_exhausted = (
                BROWSER_TASK_TOOL in self.assembly.tool_keys and await self._browser_argument_budget_exhausted(session)
            )
        model_calls = counts.get("model_request", 0)
        closing = (
            business_calls >= self.settings.tool_total_calls_per_run
            or model_calls >= self.settings.model_max_calls_per_run - int(reserve_final)
        )
        exhausted = frozenset(
            spec.key
            for spec in self.assembly.tools
            if closing
            or counts.get(spec.key, 0) >= self._call_limit(spec)
            or (spec.key == BROWSER_TASK_TOOL and browser_arguments_exhausted)
        )
        return ToolBudgetSnapshot(exhausted, closing, business_calls, model_calls)

    async def exhausted_tool_keys(self) -> frozenset[str]:
        """兼容现有调用方，返回当前不再对模型提供的工具集合。"""
        return (await self.budget_snapshot()).exhausted

    async def _begin(
        self, name: str, limit: int, spec: ToolSpec | None = None, *, reserve_final: bool = False,
        browser_arguments_invalid: bool = False,
    ) -> tuple[UUID, bool]:
        """锁定运行后按能力计数，防止并行调用绕过次数限制。

        Args:
            name: 已注册能力名。
            limit: 该能力配额。
            spec: 可选的工具声明，用于在审计行记录风险。
            reserve_final: 子助手要保留主助手最后一次模型调用。
            browser_arguments_invalid: 浏览器入参在进入处理器前被校验拒绝。

        Returns:
            审计 ID 和是否允许执行。
        """
        async with self.factory.begin() as session:
            await session.scalar(select(Run).where(Run.id == self.run_id).with_for_update())
            await self._scope(session)
            count = await session.scalar(
                select(func.count())
                .select_from(ToolCall)
                .where(
                    ToolCall.run_id == self.run_id, ToolCall.tool_name == name, ToolCall.budget_reserved.is_(True)
                )
            )
            allowed = (count or 0) < limit
            if allowed and name == BROWSER_TASK_TOOL:
                allowed = not await self._browser_argument_budget_exhausted(session)
            is_system = spec is None or spec.system
            if name != "model_request":
                total = await session.scalar(
                    select(func.count()).select_from(ToolCall).where(
                        ToolCall.run_id == self.run_id,
                        ToolCall.is_system.is_(False),
                        ToolCall.budget_reserved.is_(True),
                    )
                )
                model_calls = await session.scalar(
                    select(func.count()).select_from(ToolCall).where(
                        ToolCall.run_id == self.run_id,
                        ToolCall.tool_name == "model_request",
                        ToolCall.budget_reserved.is_(True),
                    )
                )
                allowed = (
                    allowed and (total or 0) < self.settings.tool_total_calls_per_run
                    and (model_calls or 0) < self.settings.model_max_calls_per_run - int(reserve_final)
                )
            identifier = uuid4()
            # 在持有运行锁时记录校验失败，防止并行请求都把自己视作第一次失败。
            rejected_arguments = allowed and browser_arguments_invalid
            session.add(
                ToolCall(
                    id=identifier,
                    run_id=self.run_id,
                    tool_name=name,
                    is_system=is_system,
                    budget_reserved=allowed and not rejected_arguments,
                    error_code=INVALID_ARGUMENTS_CODE if rejected_arguments else None,
                    tool_version=spec.version if spec is not None else None,
                    risk_level=spec.risk if spec is not None else None,
                    approval_required=spec.approval == "always" if spec is not None else False,
                )
            )
            return identifier, allowed

    async def _stats(self, arguments: RunStatsArgs) -> RunStatsResult:
        """查询当前用户与空间的运行聚合，不读取消息。

        Args:
            arguments: 已严格校验的查询条件。

        Returns:
            状态分布，包含本次运行。
        """
        async with self.factory() as session:
            scope = await self._scope(session)
        return await query_run_stats(self.factory, scope, arguments)

    async def _knowledge(self, arguments: KnowledgeSearchArgs) -> dict[str, object]:
        """按当前运行身份检索知识库，权限不接受模型参数。

        Args:
            arguments: 查询条件与可选知识库 ID。

        Returns:
            带应用侧来源的片段。

        Raises:
            ApplicationError: 知识库未启用。
        """
        if not self.settings.knowledge_enabled or self.knowledge_service is None:
            raise ApplicationError("KNOWLEDGE_DISABLED", "知识库功能未启用", 503)
        async with self.factory() as session:
            scope = await self._scope(session)
        result = await self.knowledge_service.retrieve(scope, arguments)
        chunks = []
        # 主图和子图共享此运行执行器；分配编号期间没有 await，并行召回同一片段时也沿用原编号。
        for chunk in result.chunks:
            key = (chunk.document_id, chunk.content)
            index = self.citation_indices.setdefault(key, len(self.citation_indices) + 1)
            chunks.append({**chunk.model_dump(mode="json"), "index": index})
        return {"chunks": chunks}

    async def _finish(
        self,
        identifier: UUID,
        status: str,
        result: str | None,
        error_code: str | None,
        days: int | None = None,
        *,
        from_statuses: tuple[str, ...] = ("running", "awaiting_approval"),
        diagnostics: Mapping[str, object] | None = None,
        source_chunks: list[dict[str, object]] | None = None,
    ) -> None:
        """只更新当前运行的审计，成功提交前再次检查权限。

        Args:
            identifier: 本次审计 ID。
            status: 终态。
            result: 脱敏审计摘要。
            error_code: 安全错误码。
            days: 旧运行统计字段。
            from_statuses: 允许迁移的起始状态。
            diagnostics: 从适配器取得的有界诊断字段。
            source_chunks: 与成功工具结果一同提交的引用摘录。
        """
        async with self.factory.begin() as session:
            if status == "completed":
                await self._scope(session)
            now = datetime.now(UTC)
            row = (
                await session.execute(
                    update(ToolCall)
                    .where(
                        ToolCall.id == identifier,
                        ToolCall.run_id == self.run_id,
                        ToolCall.status.in_(from_statuses),
                    )
                    .values(
                        status=status, days=days, result=result, error_code=error_code,
                        finished_at=now, source_chunks=source_chunks,
                    )
                    .returning(ToolCall.tool_name, ToolCall.created_at)
                )
            ).one_or_none()
        if row is None:
            return
        tool_name, created_at = row
        spec = self.assembly.tool_map.get(tool_name)
        connector_key = spec.connector_key if spec is not None else None
        is_model = tool_name == "model_request"
        emit_system_log(
            component="model" if is_model else "connector" if connector_key is not None else "tool",
            event="model_finished" if is_model else "tool_finished",
            outcome="success" if status == "completed" else "error" if status == "failed" else "warning",
            run_id=self.run_id,
            tool_call_id=identifier,
            connector_key=connector_key,
            tool_name=tool_name,
            error_code=error_code,
            duration_ms=max(0.0, round((now - created_at).total_seconds() * 1000, 2)),
            details=diagnostics,
        )

    def _context(self, scope: ResourceScope, conversation_id: UUID, tool_call_id: UUID | None = None) -> ToolContext:
        """构造单次调用的可信上下文。

        Args:
            scope: 已验证用户和空间。
            conversation_id: 当前对话。

        Returns:
            工具上下文。
        """
        return ToolContext(
            executor=self,
            factory=self.factory,
            settings=self.settings,
            run_id=self.run_id,
            conversation_id=conversation_id,
            scope=scope,
            tool_call_id=tool_call_id,
            knowledge_service=self.knowledge_service,
            schedule_store=self.schedule_store,
            assembly=self.assembly,
            skills={item.key: item for item in self.assembly.skills},
        )

    @staticmethod
    def _envelope(ok: bool, identifier: UUID, risk: str, data: object) -> str:
        """统一工具结果协议，模型只看到业务数据与审计标识。

        Args:
            ok: 是否成功。
            identifier: 审计 ID。
            risk: 风险级别。
            data: 业务结果。

        Returns:
            JSON 字符串。
        """
        return json.dumps(
            {"ok": ok, "audit_id": str(identifier), "risk": risk, "data": data},
            ensure_ascii=False,
            default=str,
        )

    async def invoke(self, name: str, raw_arguments: dict[str, object], *, reserve_final: bool = False) -> str:
        """统一注册表入口，返回有审计依据的 JSON 结果。

        Args:
            name: 稳定工具标识。
            raw_arguments: 不可信模型参数，不原样存储或回显。
            reserve_final: 子助手的工具动作不得消耗主助手最后一次模型调用。

        Returns:
            成功结果或明确失败状态。
        """
        if not self.settings.tools_enabled:
            raise ApplicationError("TOOL_NOT_ALLOWED", "当前工具未获授权", 403)
        spec = self.assembly.tool_map.get(name)
        if spec is None:
            raise ApplicationError("TOOL_NOT_ALLOWED", "当前工具未获授权", 403)
        arguments: BaseModel | None = None
        browser_arguments_invalid = False
        if name == BROWSER_TASK_TOOL:
            try:
                arguments = spec.args_model.model_validate(raw_arguments)
            except ValidationError:
                browser_arguments_invalid = True
        # 系统工具按自身配额，业务工具再受全局单次运行上限约束。
        limit = self._call_limit(spec)
        identifier, allowed = await self._begin(
            name, limit, spec, reserve_final=reserve_final, browser_arguments_invalid=browser_arguments_invalid,
        )
        approval_approved = False
        connector_write_started = False
        try:
            if not allowed:
                raise ApplicationError("TOOL_CALL_LIMIT", "本次回答的工具调用次数已达上限", 422)
            if browser_arguments_invalid:
                raise ApplicationError(INVALID_ARGUMENTS_CODE, BROWSER_ARGUMENT_HINT, 422)
            if arguments is None:
                arguments = spec.args_model.model_validate(raw_arguments)
            if spec.approval == "always":
                if self.approval_service is None:
                    raise ApplicationError("APPROVAL_UNAVAILABLE", "当前环境未启用写操作审批", 503)
                decision = await self.approval_service.request_and_wait(self, spec, arguments, identifier)
                if decision != "approved":
                    status = "denied" if decision == "rejected" else "expired" if decision == "expired" else "cancelled"
                    code = {
                        "denied": "APPROVAL_REJECTED",
                        "expired": "APPROVAL_EXPIRED",
                        "cancelled": "APPROVAL_CANCELLED",
                    }[status]
                    await self._finish(
                        identifier,
                        status,
                        None,
                        code,
                        from_statuses=("awaiting_approval",),
                    )
                    return json.dumps(
                        {
                            "ok": False,
                            "audit_id": str(identifier),
                            "risk": spec.risk,
                            "error_code": code,
                        },
                        ensure_ascii=False,
                    )
                approval_approved = True
            async def execute() -> object:
                """将鉴权和超时纳入实际调用，重复检测不能复用旧身份。"""
                nonlocal connector_write_started
                assert arguments is not None
                async with asyncio.timeout(spec.timeout_seconds):
                    async with self.factory() as session:
                        scope, conversation_id = await self._scope_row(session)
                        if approval_approved:
                            # 管理员可能在成员查看审批卡期间停用了工具。
                            enabled = await session.scalar(
                                select(WorkspaceToolPolicy.enabled).filter_by(
                                    workspace_id=scope.workspace_id, tool_key=name
                                )
                            )
                            if enabled is False:
                                raise ApplicationError("TOOL_NOT_ALLOWED", "当前空间已停用此工具", 403)
                    if not spec.allows_user(scope.user_id):
                        raise ApplicationError("TOOL_NOT_ALLOWED", "当前工具未获授权", 403)
                    connector_write_started = approval_approved and spec.source == "connector" and spec.risk != "read"
                    return await spec.handler(self._context(scope, conversation_id, identifier), arguments)
            if spec.risk == "read" and spec.approval == "never" and not spec.system:
                result = await self.progress_guard.execute(name, arguments.model_dump(mode="json"), execute)
            else:
                result = await execute()
            audit = spec.audit(arguments, result)
            raw_days = getattr(arguments, "days", None)
            days = raw_days if isinstance(raw_days, int) else None
            source_chunks = None
            if name == KNOWLEDGE_TOOL and isinstance(result, dict):
                source_chunks = []
                for chunk in result["chunks"]:
                    citation = KnowledgeCitation.model_validate(chunk)
                    citation.content = citation_excerpt(citation.content, citation.positions)
                    source_chunks.append(citation.model_dump(mode="json"))
            await self._finish(
                identifier, "completed", json.dumps(audit, ensure_ascii=False, default=str), None, days,
                source_chunks=source_chunks,
            )
            if approval_approved and self.approval_service is not None:
                await self.approval_service.mark_executed(identifier)
            return self._envelope(True, identifier, spec.risk, result)
        except asyncio.CancelledError:
            # 停机和用户取消都会中断协程，由运行终态决定批准记录是否可恢复。
            if approval_approved and name == "create_scheduled_task":
                raise
            if approval_approved and self.approval_service is not None:
                await self.approval_service.mark_failed(identifier)
            raw_days = getattr(arguments, "days", None)
            days = raw_days if isinstance(raw_days, int) else None
            code = CONNECTOR_ERRORS["outcome_unknown"][0] if connector_write_started else "TOOL_CANCELLED"
            await self._finish(identifier, "cancelled", None, code, days)
            raise
        except Exception as exc:
            if approval_approved and self.approval_service is not None:
                await self.approval_service.mark_failed(identifier)
            error_message: str | None = None
            diagnostics: Mapping[str, object] | None = None
            if isinstance(exc, ConnectorError):
                # 仅公开白名单分类和固定提示，CLI stderr 可能含账号信息或凭证。
                code, error_message = CONNECTOR_ERRORS.get(exc.code, ("TOOL_EXECUTION_FAILED", None))
                diagnostics = exc.diagnostics or {"phase": CONNECTOR_PHASES.get(exc.code)}
            elif isinstance(exc, ValidationError):
                code = INVALID_ARGUMENTS_CODE
                diagnostics = {"phase": "request_validation"}
            elif isinstance(exc, TimeoutError):
                if connector_write_started:
                    code, error_message = CONNECTOR_ERRORS["outcome_unknown"]
                else:
                    code = "TOOL_TIMEOUT"
                diagnostics = {"phase": "transport"}
            elif isinstance(exc, ApplicationError):
                code = exc.code
                if browser_arguments_invalid and code == INVALID_ARGUMENTS_CODE:
                    error_message = exc.message
                    diagnostics = {"phase": "request_validation"}
                elif code.startswith(("REPORT_", "PROGRESS_")) or code in {"TOOL_NO_PROGRESS", "TOOL_CALL_LIMIT"}:
                    error_message = exc.message
            else:
                code = "TOOL_EXECUTION_FAILED"
            raw_days = getattr(arguments, "days", None)
            days = raw_days if isinstance(raw_days, int) else None
            await self._finish(
                identifier,
                "failed",
                None,
                code,
                days,
                from_statuses=("running", "awaiting_approval"),
                diagnostics=diagnostics,
            )
            if code in ACCESS_CODES:
                raise ApplicationError("ACCESS_REVOKED", "工具执行权限已失效", 403) from exc
            failure: dict[str, object] = {
                "ok": False,
                "audit_id": str(identifier),
                "risk": spec.risk,
                "error_code": code,
            }
            if error_message is not None:
                failure["error_message"] = error_message
            return json.dumps(failure, ensure_ascii=False)


async def list_tool_calls(
    factory: async_sessionmaker[AsyncSession], run_id: UUID, scope: ResourceScope, *, legacy_enabled: bool = True,
) -> list[ToolCallView]:
    """按运行归属读取审计，不能通过列表访问其他人的结果。

    Args:
        factory: 独立数据库会话工厂。
        run_id: 目标运行。
        scope: 已验证用户和空间。
        legacy_enabled: 是否仍向用户提供旧引擎知识库的引用。

    Returns:
        按调用时间排列的安全记录。
    """
    async with factory() as session:
        await require_membership(session, scope)
        rows = await session.scalars(
            select(ToolCall)
            .join(Run)
            .join(Conversation)
            .where(
                Run.id == run_id,
                Conversation.workspace_id == scope.workspace_id,
                Conversation.created_by_user_id == scope.user_id,
            )
            .order_by(ToolCall.created_at, ToolCall.id)
        )
        views = [ToolCallView.model_validate(row) for row in rows]
        document_ids = {chunk.document_id for view in views for chunk in view.source_chunks or []}
        if document_ids:
            readable = set(await session.scalars(
                select(KnowledgeDocument.id)
                .join(KnowledgeBase, KnowledgeBase.id == KnowledgeDocument.kb_id)
                .where(
                    KnowledgeDocument.id.in_(document_ids),
                    KnowledgeDocument.workspace_id == scope.workspace_id,
                    KnowledgeBase.workspace_id == scope.workspace_id,
                    KnowledgeService.library_enabled(legacy_enabled),
                    KnowledgeBase.status != "deleting",
                    KnowledgeDocument.status != "deleting",
                    library_visible(scope.user_id),
                    KnowledgeService.document_readable(scope),
                    or_(
                        KnowledgeBase.control_kind.is_(None),
                        KnowledgeDocument.is_current.is_(True),
                        KnowledgeBase.owner_user_id == scope.user_id,
                        library_role(scope.user_id, "history"),
                        library_role(scope.user_id, "manager"),
                        library_role(scope.user_id, "publisher"),
                    ),
                )
            ))
            redacted_sources: set[str] = set()
            for view in views:
                if view.source_chunks:
                    visible = [chunk for chunk in view.source_chunks if chunk.document_id in readable]
                    if len(visible) < len(view.source_chunks):
                        redacted_sources.add(str(view.id))
                        if view.tool_name == KNOWLEDGE_TOOL and view.result:
                            # 新旧界面分别从摘录和审计摘要读取文件名，两处必须使用同一份可见清单。
                            audit = json.loads(view.result)
                            audit["chunks"] = [
                                chunk.model_dump(mode="json", include={"document_id", "document_name", "similarity"})
                                for chunk in visible
                            ]
                            view.result = json.dumps(audit, ensure_ascii=False)
                    view.source_chunks = visible
            # 摘要可能来自已撤权的片段，读取历史时间线时一并收回。
            for view in views:
                if redacted_sources and view.tool_name == PROGRESS_TOOL and view.result:
                    if json.loads(view.result).get("source_call_id") in redacted_sources:
                        view.result = None
        return views
