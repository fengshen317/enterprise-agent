"""受控版本审批、发行和签收，复用知识库的空间与内容权限。"""

import logging
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, Select, and_, false, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.errors import ApplicationError
from app.models.document_control import (
    DocumentControlApprovalReassignment,
    DocumentControlApprovalRun,
    DocumentControlApprovalTask,
    DocumentControlEvent,
    DocumentControlEventType,
    DocumentControlIssue,
    DocumentControlReceipt,
    DocumentControlReleaseSchedule,
    DocumentControlReminder,
    DocumentControlRevision,
)
from app.models.identity import User, WorkspaceMembership
from app.models.knowledge import (
    KnowledgeBase,
    KnowledgeDocument,
    KnowledgeDocumentGrant,
    KnowledgeIndexRun,
    KnowledgeLibraryGrant,
    KnowledgePermissionAudit,
)
from app.schemas.auth import ResourceScope
from app.schemas.document_control import (
    DocumentControlActivityView,
    DocumentControlApprovalNodeView,
    DocumentControlApprovalTaskView,
    DocumentControlEventView,
    DocumentControlInbox,
    DocumentControlIssueView,
    DocumentControlMember,
    DocumentControlReceiptTask,
    DocumentControlRecipient,
    DocumentControlReminderTask,
    DocumentControlReviewTask,
    DocumentControlRevisionView,
    DocumentControlSettings,
    DocumentControlSettingsUpdate,
    DocumentControlWorkflow,
    DocumentTimelineEntry,
    ReviewDecision,
)
from app.schemas.knowledge import KnowledgeLibraryAction
from app.services.auth import require_membership
from app.services.document_operations import DocumentWrite
from app.services.knowledge import KnowledgeService
from app.services.knowledge_permissions import library_actions, library_role, library_visible

CONTROL_KINDS = ("department", "project")
logger = logging.getLogger(__name__)
UNAVAILABLE_DOCUMENT_STATUSES = ("uploading", "deleting", "delete_failed")
UNRELEASED_STATUSES = ("review", "returned", "approved")


def _stored_settings(kb: KnowledgeBase) -> DocumentControlSettings | None:
    """仅分离并发控制版本号，其他未知字段仍需严格校验。"""
    if not kb.document_control_config:
        return None
    return DocumentControlSettings.model_validate({
        key: value for key, value in kb.document_control_config.items() if key != "_version"
    })


def _approval_template_snapshot(
    configured: DocumentControlSettings | None,
    nodes: list[dict[str, Any]],
) -> dict[str, Any]:
    """把审批配置转成 JSON 可持久化的快照，兼容临时指定审批人的旧入口。

    Args:
        configured: 知识库保存的审批模板；不存在时使用本次送审节点构造默认模板。
        nodes: 本次审批节点，人员 ID 在服务内部以 UUID 表示。

    Returns:
        所有枚举、UUID 等值均已转为 JSON 基础类型的审批快照。
    """
    snapshot = configured or DocumentControlSettings.model_validate({"nodes": nodes})
    return snapshot.model_dump(mode="json")


class DocumentControlService:
    """在一个库行锁下推进物理版本状态，保持检索指针和发行记录一致。"""

    def __init__(self, knowledge: KnowledgeService) -> None:
        """与知识库共用会话工厂和鉴权规则。"""
        self.knowledge = knowledge
        self.factory = knowledge.factory

    @staticmethod
    def _source_filter(scope: ResourceScope) -> ColumnElement[bool]:
        """过滤当前空间中仍有原件且对本人可读的物理版本。"""
        return and_(
            KnowledgeDocument.workspace_id == scope.workspace_id,
            KnowledgeDocument.object_key.is_not(None),
            KnowledgeDocument.status.not_in(UNAVAILABLE_DOCUMENT_STATUSES),
            KnowledgeDocument.error_code.is_distinct_from("KNOWLEDGE_OBJECT_WRITE_FAILED"),
            KnowledgeService.document_readable(scope),
        )

    @staticmethod
    def _library_filter(scope: ResourceScope) -> ColumnElement[bool]:
        """只从当前空间的可用原生受控库读取任务。"""
        return and_(
            KnowledgeBase.workspace_id == scope.workspace_id,
            KnowledgeBase.backend == "native",
            KnowledgeBase.control_kind.in_(CONTROL_KINDS),
            KnowledgeBase.status == "ready",
            KnowledgeBase.migration_phase.is_(None),
            library_visible(scope.user_id),
        )

    @staticmethod
    def _active_members(
        scope: ResourceScope,
        kb: KnowledgeBase,
        *,
        reviewers: bool = False,
    ) -> Select[tuple[UUID, str]]:
        """成员查验和候选名单使用相同的账号、空间和库可见性。"""
        statement = (
            select(User.id, User.display_name)
            .join(WorkspaceMembership)
            .where(
                WorkspaceMembership.workspace_id == scope.workspace_id,
                WorkspaceMembership.status == "active",
                User.status == "active",
            )
        )
        visible = (
            select(KnowledgeBase.id)
            .where(
                KnowledgeBase.id == kb.id,
                library_visible(WorkspaceMembership.user_id),
            )
            .correlate(WorkspaceMembership)
        )
        if reviewers:
            visible = visible.where(
                or_(
                    KnowledgeBase.permissions_revision == 0,
                    library_role(WorkspaceMembership.user_id, "reviewer"),
                )
            )
        return statement.where(visible.exists())

    @staticmethod
    def _revision_filter() -> ColumnElement[bool]:
        """工作流状态和发布指针同时成立时才向工作台展示。"""
        revision = DocumentControlRevision
        doc = KnowledgeDocument
        return or_(
            and_(
                doc.is_current.is_(False),
                doc.published_at.is_(None),
                or_(revision.document_id.is_(None), revision.status.in_(UNRELEASED_STATUSES)),
            ),
            and_(doc.is_current.is_(True), doc.published_at.is_not(None), revision.status == "released"),
            and_(doc.is_current.is_(False), doc.published_at.is_not(None), revision.status == "superseded"),
        )

    @staticmethod
    def _pending_review(scope: ResourceScope) -> ColumnElement[bool]:
        """普通成员只能看到分配给本人且仍处在当前审批节点的版本。"""
        task_pending = (
            select(DocumentControlApprovalTask.id)
            .join(
                DocumentControlApprovalRun,
                DocumentControlApprovalRun.id == DocumentControlApprovalTask.run_id,
            )
            .where(
                DocumentControlApprovalRun.document_id == KnowledgeDocument.id,
                DocumentControlApprovalRun.status == "review",
                DocumentControlApprovalTask.node_index == DocumentControlApprovalRun.current_node_index,
                DocumentControlApprovalTask.assignee_id == scope.user_id,
                DocumentControlApprovalTask.status == "pending",
            )
            .exists()
        )
        approval_run_exists = (
            select(DocumentControlApprovalRun.id)
            .where(
                DocumentControlApprovalRun.document_id == KnowledgeDocument.id,
                DocumentControlApprovalRun.status.in_(("review", "needs_reassignment")),
            )
            .exists()
        )
        legacy_pending = and_(
            DocumentControlRevision.reviewer_id == scope.user_id,
            DocumentControlRevision.status == "review",
            ~approval_run_exists,
        )
        return and_(
            or_(task_pending, legacy_pending),
            KnowledgeDocument.is_current.is_(False),
            KnowledgeDocument.published_at.is_(None),
        )

    def _receipts(
        self,
        scope: ResourceScope,
    ) -> Select[tuple[DocumentControlIssue, KnowledgeDocument, DocumentControlReceipt, str, str]]:
        """发行明细必须能关联到本空间当前可读的合法版本。"""
        waiver_actor = aliased(User)
        return (
            select(
                DocumentControlIssue,
                KnowledgeDocument,
                DocumentControlReceipt,
                User.display_name,
                waiver_actor.display_name,
            )
            .select_from(DocumentControlIssue)
            .join(DocumentControlRevision, DocumentControlRevision.document_id == DocumentControlIssue.document_id)
            .join(KnowledgeDocument, KnowledgeDocument.id == DocumentControlRevision.document_id)
            .join(KnowledgeBase, KnowledgeBase.id == KnowledgeDocument.kb_id)
            .join(DocumentControlReceipt, DocumentControlReceipt.issue_id == DocumentControlIssue.id)
            .join(User, User.id == DocumentControlReceipt.user_id)
            .outerjoin(waiver_actor, waiver_actor.id == DocumentControlReceipt.waived_by)
            .where(
                self._source_filter(scope),
                self._library_filter(scope),
                self._revision_filter(),
                DocumentControlIssue.workspace_id == scope.workspace_id,
                DocumentControlReceipt.workspace_id == scope.workspace_id,
                DocumentControlRevision.status.in_(("released", "superseded")),
            )
        )

    async def library_workflow(self, scope: ResourceScope, kb_id: UUID) -> DocumentControlWorkflow:
        """列出管理者可读的全部流程，普通成员只能查看本人的待审和现行收文。"""
        async with self.factory() as session:
            role = await self.knowledge._role(session, scope)
            kb = await self._controlled_library(session, scope, kb_id)
            actions = await library_actions(session, kb, scope.user_id, role)
            revisions = (
                select(KnowledgeDocument, DocumentControlRevision, User.display_name)
                .outerjoin(DocumentControlRevision, DocumentControlRevision.document_id == KnowledgeDocument.id)
                .outerjoin(User, User.id == DocumentControlRevision.reviewer_id)
                .where(KnowledgeDocument.kb_id == kb.id, self._source_filter(scope), self._revision_filter())
                .where(self.knowledge.controlled_version_visible(scope, actions))
            )
            if not {"manage", "publish"}.intersection(actions):
                own_work = and_(
                    KnowledgeDocument.published_at.is_(None),
                    or_(
                        KnowledgeDocument.uploaded_by_user_id == scope.user_id,
                        KnowledgeDocument.editor_user_ids.contains([str(scope.user_id)]),
                    ),
                )
                revisions = revisions.where(
                    or_(
                        own_work if "contribute" in actions else false(),
                        self._pending_review(scope) if "review" in actions else false(),
                    )
                )
            receipts = self._receipts(scope).where(KnowledgeDocument.kb_id == kb.id)
            members: list[DocumentControlMember] = []
            reviewers: list[DocumentControlMember] = []
            if "contribute" in actions or "manage" in actions:
                rows = await session.execute(
                    self._active_members(scope, kb, reviewers=True).order_by(User.display_name, User.id)
                )
                reviewers = [DocumentControlMember(user_id=user_id, display_name=name) for user_id, name in rows]
            if "publish" in actions:
                rows = await session.execute(self._active_members(scope, kb).order_by(User.display_name, User.id))
                members = [DocumentControlMember(user_id=user_id, display_name=name) for user_id, name in rows]
            else:
                receipts = receipts.where(
                    DocumentControlReceipt.user_id == scope.user_id,
                    KnowledgeDocument.is_current.is_(True),
                )
            revision_rows = (
                await session.execute(
                    revisions.order_by(
                        KnowledgeDocument.created_at.desc(),
                        KnowledgeDocument.id,
                    )
                )
            ).all()
            document_ids = {doc.id for doc, _, _ in revision_rows}
            latest_runs: dict[UUID, DocumentControlApprovalRun] = {}
            latest_schedules: dict[UUID, DocumentControlReleaseSchedule] = {}
            task_rows_by_run: dict[UUID, list[tuple[DocumentControlApprovalTask, str]]] = defaultdict(list)
            display_names: dict[UUID, str] = {}
            if document_ids:
                release_schedules = await session.scalars(
                    select(DocumentControlReleaseSchedule)
                    .where(
                        DocumentControlReleaseSchedule.document_id.in_(document_ids),
                        DocumentControlReleaseSchedule.status.in_(("queued", "processing", "failed")),
                    )
                    .order_by(DocumentControlReleaseSchedule.scheduled_at.desc())
                )
                for schedule in release_schedules:
                    latest_schedules.setdefault(schedule.document_id, schedule)
                run_rows = await session.scalars(
                    select(DocumentControlApprovalRun)
                    .where(
                        DocumentControlApprovalRun.document_id.in_(document_ids),
                    )
                    .order_by(DocumentControlApprovalRun.round_number.desc())
                )
                for found_run in run_rows:
                    latest_runs.setdefault(found_run.document_id, found_run)
                run_ids = {approval_run.id for approval_run in latest_runs.values()}
                if run_ids:
                    task_rows = await session.execute(
                        select(DocumentControlApprovalTask, User.display_name)
                        .join(User, User.id == DocumentControlApprovalTask.assignee_id)
                        .where(DocumentControlApprovalTask.run_id.in_(run_ids))
                        .order_by(DocumentControlApprovalTask.node_index, DocumentControlApprovalTask.assigned_at),
                    )
                    for task, task_name in task_rows:
                        task_rows_by_run[task.run_id].append((task, task_name))
                        display_names[task.assignee_id] = task_name
                configured_assignees = {
                    UUID(str(person_id))
                    for approval_run in latest_runs.values()
                    for node in approval_run.template_snapshot.get("nodes", [])
                    for person_id in node.get("reviewer_ids", [])
                }
                if configured_assignees:
                    directory = await session.execute(
                        select(User.id, User.display_name).where(
                            User.id.in_(configured_assignees),
                        )
                    )
                    display_names.update({user_id: user_name for user_id, user_name in directory})
            restricted_roots = {doc.version_root_id or doc.id for doc, _, _ in revision_rows if doc.restricted}
            reader_map: dict[UUID, set[UUID]] = defaultdict(set)
            candidate_ids = {member.user_id for member in reviewers}
            # 审批人未必有权列举候选人。仅校验已出现在可见流程中的人员，避免误报改派或扩大名单。
            eligible_ids = candidate_ids
            if display_names and not {"contribute", "manage"}.intersection(actions):
                assigned_members = self._active_members(scope, kb, reviewers=True).where(
                    User.id.in_(list(display_names))
                )
                eligible_ids = set(await session.scalars(assigned_members))
            if restricted_roots and eligible_ids:
                readers = await session.execute(
                    select(
                        KnowledgeDocumentGrant.document_id,
                        KnowledgeDocumentGrant.user_id,
                    ).where(
                        KnowledgeDocumentGrant.workspace_id == scope.workspace_id,
                        KnowledgeDocumentGrant.document_id.in_(restricted_roots),
                        KnowledgeDocumentGrant.user_id.in_(eligible_ids),
                    )
                )
                for root_id, user_id in readers:
                    reader_map[root_id].add(user_id)
            revision_views = []
            for doc, row, name in revision_rows:
                valid_ids = eligible_ids & reader_map[doc.version_root_id or doc.id] if doc.restricted else eligible_ids
                current_run = latest_runs.get(doc.id)
                approval_nodes: list[DocumentControlApprovalNodeView] = []
                current_assignees: list[DocumentControlMember] = []
                current_node_index: int | None = None
                current_node_name: str | None = None
                current_round: int | None = None
                if current_run is not None:
                    current_round = current_run.round_number
                    current_node_index = (
                        current_run.current_node_index
                        if current_run.status
                        in (
                            "review",
                            "needs_reassignment",
                            "returned",
                        )
                        else None
                    )
                    node_tasks = task_rows_by_run.get(current_run.id, [])
                    can_read_comments = "manage" in actions or any(
                        task.assignee_id == scope.user_id for task, _ in node_tasks
                    )
                    for node_index, node in enumerate(current_run.template_snapshot.get("nodes", [])):
                        assigned = [
                            (task, task_name) for task, task_name in node_tasks if task.node_index == node_index
                        ]
                        assigned_by_id = {task.assignee_id: (task, task_name) for task, task_name in assigned}
                        assignee_ids = [UUID(str(item)) for item in node.get("reviewer_ids", [])]
                        if (
                            current_run.status in ("approved", "released")
                            or node_index < current_run.current_node_index
                        ):
                            node_state = "completed"
                        elif current_run.status == "returned" and node_index == current_run.current_node_index:
                            node_state = "returned"
                        elif (
                            current_run.status == "needs_reassignment" and node_index == current_run.current_node_index
                        ):
                            node_state = "needs_reassignment"
                        elif current_run.status == "review" and node_index == current_run.current_node_index:
                            node_state = "current"
                        else:
                            node_state = "future"
                        task_views = [
                            DocumentControlApprovalTaskView(
                                task_id=assigned_by_id[user_id][0].id if user_id in assigned_by_id else None,
                                user_id=user_id,
                                eligible=user_id in valid_ids,
                                display_name=(
                                    assigned_by_id[user_id][1]
                                    if user_id in assigned_by_id
                                    else display_names.get(user_id, "成员已失效")
                                ),
                                status=cast(
                                    Literal["pending", "approved", "returned", "closed"],
                                    assigned_by_id[user_id][0].status if user_id in assigned_by_id else "pending",
                                ),
                                comment=(assigned_by_id[user_id][0].comment or None)
                                if can_read_comments and user_id in assigned_by_id
                                else None,
                                assigned_at=assigned_by_id[user_id][0].assigned_at
                                if user_id in assigned_by_id
                                else None,
                                due_at=assigned_by_id[user_id][0].due_at if user_id in assigned_by_id else None,
                                decided_at=assigned_by_id[user_id][0].decided_at if user_id in assigned_by_id else None,
                            )
                            for user_id in assignee_ids
                        ]
                        if (
                            current_run.status == "review"
                            and node_index == current_run.current_node_index
                            and any(
                                task.status == "pending" and task.assignee_id not in valid_ids
                                for task, _ in assigned
                            )
                        ):
                            node_state = "needs_reassignment"
                        entered_at = min((task.assigned_at for task, _ in assigned), default=None)
                        due_at = min(
                            (task.due_at for task, _ in assigned if task.status == "pending" and task.due_at),
                            default=None,
                        )
                        approval_nodes.append(
                            DocumentControlApprovalNodeView(
                                index=node_index,
                                name=str(node.get("name", "审批")),
                                decision_mode=cast(Literal["all", "any"], str(node.get("decision_mode", "all"))),
                                status=cast(
                                    Literal["completed", "current", "future", "returned", "needs_reassignment"],
                                    node_state,
                                ),
                                entered_at=entered_at,
                                due_at=due_at,
                                tasks=task_views,
                            )
                        )
                    if current_node_index is not None and current_node_index < len(approval_nodes):
                        current_node_name = approval_nodes[current_node_index].name
                        current_assignees = [
                            DocumentControlMember(user_id=task.user_id, display_name=task.display_name)
                            for task in approval_nodes[current_node_index].tasks
                            if task.status == "pending"
                        ]
                excluded = {doc.uploaded_by_user_id, *(UUID(value) for value in doc.editor_user_ids)}
                if doc.restricted:
                    excluded.update(candidate_ids - reader_map[doc.version_root_id or doc.id])
                can_submit = "contribute" in actions and (
                    not doc.enforce_edit_baseline or doc.uploaded_by_user_id == scope.user_id
                )
                revision_views.append(
                    DocumentControlRevisionView(
                        document_id=doc.id,
                        status=row.status if row else "draft",
                        reviewer_id=row.reviewer_id if row else None,
                        reviewer_name=name,
                        comment=row.comment if row else "",
                        expected_current_id=row.expected_current_id if row else None,
                        ineligible_reviewer_ids=sorted(excluded),
                        can_submit=can_submit,
                        can_reassign=bool(
                            "manage" in actions
                            and current_run is not None
                            and current_run.status == "review"
                            and current_node_index is not None
                            and current_node_index < len(approval_nodes)
                            and approval_nodes[current_node_index].status == "needs_reassignment"
                        ),
                        state_version=current_run.state_version if current_run else None,
                        scheduled_release_at=(
                            latest_schedules[doc.id].scheduled_at if doc.id in latest_schedules else None
                        ),
                        scheduled_release_status=(
                            cast(
                                Literal["queued", "processing", "released", "failed", "cancelled"],
                                latest_schedules[doc.id].status,
                            )
                            if doc.id in latest_schedules
                            else None
                        ),
                        scheduled_release_error=(
                            latest_schedules[doc.id].error_code
                            if doc.id in latest_schedules and "manage" in actions
                            else None
                        ),
                        submitted_at=row.submitted_at if row else None,
                        decided_at=row.decided_at if row else None,
                        approval_round=current_round,
                        current_node_index=current_node_index,
                        current_node_name=current_node_name,
                        current_assignees=current_assignees,
                        approval_nodes=approval_nodes,
                    )
                )
            issue_map: dict[UUID, DocumentControlIssueView] = {}
            if "publish" in actions and document_ids:
                for issue in await session.scalars(
                    select(DocumentControlIssue)
                    .where(DocumentControlIssue.document_id.in_(document_ids))
                    .order_by(DocumentControlIssue.released_at.desc(), DocumentControlIssue.id)
                ):
                    issue_map[issue.id] = DocumentControlIssueView(
                        id=issue.id,
                        document_id=issue.document_id,
                        released_at=issue.released_at,
                        batch_number=issue.batch_number,
                        batch_reason=issue.batch_reason,
                        recipients=[],
                    )
            for issue, _, receipt, name, waiver_actor_name in await session.execute(
                receipts.order_by(
                    DocumentControlIssue.released_at.desc(),
                    DocumentControlIssue.id,
                    User.display_name,
                    User.id,
                )
            ):
                if issue.id not in issue_map:
                    issue_map[issue.id] = DocumentControlIssueView(
                        id=issue.id,
                        document_id=issue.document_id,
                        released_at=issue.released_at,
                        batch_number=issue.batch_number,
                        batch_reason=issue.batch_reason,
                        recipients=[],
                    )
                issue_map[issue.id].recipients.append(
                    DocumentControlRecipient(
                        user_id=receipt.user_id,
                        display_name=name,
                        acknowledged_at=receipt.acknowledged_at,
                        waived_at=receipt.waived_at,
                        waiver_reason=receipt.waiver_reason if "publish" in actions else None,
                        waived_by_name=waiver_actor_name if "publish" in actions else None,
                    )
                )
            return DocumentControlWorkflow(
                revisions=revision_views,
                members=members,
                reviewers=reviewers,
                issues=list(issue_map.values()),
                settings=_stored_settings(kb),
                settings_version=int((kb.document_control_config or {}).get("_version", 0)),
            )

    async def set_settings(
        self,
        scope: ResourceScope,
        kb_id: UUID,
        body: DocumentControlSettingsUpdate,
    ) -> DocumentControlSettings:
        """校验库内审批人资格后保存只对新送审生效的流程模板。"""
        async with self.factory.begin() as session:
            kb = await self._controlled_library(session, scope, kb_id, lock=True)
            role = await self.knowledge._role(session, scope)
            actions = await library_actions(session, kb, scope.user_id, role)
            if "manage" not in actions:
                raise ApplicationError("KNOWLEDGE_PERMISSION_DENIED", "只有知识库管理员可以配置发布流程", 403)
            current_version = int((kb.document_control_config or {}).get("_version", 0))
            if body.expected_config_version != current_version:
                raise ApplicationError(
                    "DOCUMENT_CONTROL_SETTINGS_STALE",
                    "发布流程已被其他管理员修改，请刷新后确认最新设置再保存",
                    409,
                )
            reviewer_ids = {user_id for node in body.nodes for user_id in node.reviewer_ids}
            if reviewer_ids:
                eligible = self._active_members(scope, kb, reviewers=True).where(User.id.in_(reviewer_ids))
                found = set(await session.scalars(eligible.with_only_columns(User.id)))
                if found != reviewer_ids:
                    raise ApplicationError(
                        "DOCUMENT_CONTROL_REVIEWERS_INVALID",
                        "审批人必须是本库可访问的有效审批成员",
                        422,
                    )
            if body.release_mode == "after_approval":
                if "publish" not in actions:
                    raise ApplicationError("KNOWLEDGE_PERMISSION_DENIED", "自动发布需要配置人具备发布权限", 403)
                publisher_id = scope.user_id
                if body.require_publisher_distinct and publisher_id in reviewer_ids:
                    raise ApplicationError("DOCUMENT_CONTROL_PUBLISHER_CONFLICT", "自动发布人不能同时是审批人", 422)
                recipients = set(body.auto_release_recipient_ids)
                if body.require_acknowledgment and not recipients:
                    raise ApplicationError(
                        "DOCUMENT_CONTROL_RECEIPT_REQUIRED",
                        "自动发布要求签收时必须指定签收对象",
                        422,
                    )
                if recipients:
                    active_recipients = set(
                        await session.scalars(
                            self._active_members(scope, kb).where(User.id.in_(recipients)).with_only_columns(User.id)
                        )
                    )
                    if active_recipients != recipients:
                        raise ApplicationError(
                            "DOCUMENT_CONTROL_MEMBERS_INVALID",
                            "自动发布签收对象必须是库内有效成员",
                            422,
                        )
                body = body.model_copy(update={"auto_release_actor_id": publisher_id})
            else:
                body = body.model_copy(update={"auto_release_actor_id": None, "auto_release_recipient_ids": []})
            saved_settings = body.model_dump(mode="json", exclude={"expected_config_version"})
            kb.document_control_config = {**saved_settings, "_version": current_version + 1}
            kb.updated_at = datetime.now(UTC)
            return DocumentControlSettings.model_validate(saved_settings)

    async def document_timeline(
        self, scope: ResourceScope, kb_id: UUID, document_id: UUID,
    ) -> list[DocumentTimelineEntry]:
        """合并版本事件和逐人决策，避免丢失会签、或签及重提之前的意见。"""
        async with self.factory() as session:
            kb = await self._controlled_library(session, scope, kb_id)
            role = await self.knowledge._role(session, scope)
            actions = await library_actions(session, kb, scope.user_id, role)
            query = (
                select(KnowledgeDocument)
                .outerjoin(DocumentControlRevision, DocumentControlRevision.document_id == KnowledgeDocument.id)
                .where(
                    KnowledgeDocument.id == document_id, KnowledgeDocument.kb_id == kb_id,
                    self._source_filter(scope), self._revision_filter(),
                    self.knowledge.controlled_version_visible(scope, actions),
                )
            )
            privileged = bool({"manage", "publish"}.intersection(actions))
            if not privileged:
                own = and_(
                    KnowledgeDocument.published_at.is_(None),
                    or_(
                        KnowledgeDocument.uploaded_by_user_id == scope.user_id,
                        KnowledgeDocument.editor_user_ids.contains([str(scope.user_id)]),
                    ),
                )
                query = query.where(or_(
                    own if "contribute" in actions else false(),
                    self._pending_review(scope) if "review" in actions else false(),
                ))
            doc = await session.scalar(query)
            if doc is None:
                raise ApplicationError("DOCUMENT_NOT_FOUND", "未找到该文件流程", 404)
            runs = list(await session.scalars(
                select(DocumentControlApprovalRun).where(
                    DocumentControlApprovalRun.workspace_id == scope.workspace_id,
                    DocumentControlApprovalRun.document_id == document_id,
                ).order_by(DocumentControlApprovalRun.round_number.desc())
            ))
            rounds = {run.id: run.round_number for run in runs}
            decisions = await session.execute(
                select(DocumentControlApprovalTask, User.display_name)
                .join(User, User.id == DocumentControlApprovalTask.assignee_id)
                .where(
                    DocumentControlApprovalTask.workspace_id == scope.workspace_id,
                    DocumentControlApprovalTask.document_id == document_id,
                    DocumentControlApprovalTask.status.in_(("approved", "returned")),
                )
            )
            entries: list[DocumentTimelineEntry] = []
            seen: set[tuple[UUID, str, datetime]] = set()
            for task, name in decisions:
                if task.decided_at is None:
                    continue
                seen.add((task.assignee_id, task.status, task.decided_at))
                entries.append(DocumentTimelineEntry(
                    id=task.id, document_id=doc.id, document_name=doc.name, version_number=doc.version_number,
                    actor_name=name, event_type=task.status, occurred_at=task.decided_at, comment=task.comment,
                    node_name=task.node_name, approval_round=rounds.get(task.run_id),
                ))
            events = await session.execute(
                select(DocumentControlEvent, User.display_name).join(User, User.id == DocumentControlEvent.actor_id)
                .where(DocumentControlEvent.workspace_id == scope.workspace_id,
                       DocumentControlEvent.document_id == document_id)
            )
            for event, actor in events:
                if not privileged and event.event_type not in ("submitted", "approved", "returned"):
                    continue
                # 最后一位签批人同时产生版本状态事件，时间与任务决策共用同一事务时间戳。
                if (event.actor_id, event.event_type, event.occurred_at) in seen:
                    continue
                number = next((run.round_number for run in runs if run.submitted_at <= event.occurred_at), None)
                entries.append(DocumentTimelineEntry(
                    id=event.id, document_id=doc.id, document_name=doc.name, version_number=doc.version_number,
                    actor_name=actor, event_type=event.event_type, occurred_at=event.occurred_at,
                    comment=event.comment, approval_round=number,
                ))
            return sorted(
                entries, key=lambda row: (row.occurred_at, row.event_type == "released", row.id), reverse=True
            )

    async def library_events(
        self,
        scope: ResourceScope,
        kb_id: UUID,
        offset: int,
        limit: int,
    ) -> list[DocumentControlEventView]:
        """只向库管理者返回真实审批与签收事件，按时间倒序分页。"""
        async with self.factory() as session:
            kb = await self._controlled_library(session, scope, kb_id)
            await self.knowledge.require_library_action(session, scope, kb, "manage")
            rows = await session.execute(
                select(
                    DocumentControlEvent, KnowledgeDocument.name, KnowledgeDocument.version_number, User.display_name
                )
                .join(KnowledgeDocument, KnowledgeDocument.id == DocumentControlEvent.document_id)
                .join(User, User.id == DocumentControlEvent.actor_id)
                .where(DocumentControlEvent.workspace_id == scope.workspace_id, KnowledgeDocument.kb_id == kb_id)
                .order_by(DocumentControlEvent.occurred_at.desc(), DocumentControlEvent.id.desc())
                .offset(offset)
                .limit(limit)
            )
            return [
                DocumentControlEventView(
                    id=event.id,
                    document_id=event.document_id,
                    document_name=name,
                    version_number=version,
                    actor_name=actor,
                    event_type=event.event_type,
                    occurred_at=event.occurred_at,
                    comment=event.comment,
                )
                for event, name, version, actor in rows
            ]

    async def library_activity(
        self,
        scope: ResourceScope,
        kb_id: UUID,
        offset: int,
        limit: int,
    ) -> list[DocumentControlActivityView]:
        """按全局时间顺序聚合三类真实记录，服务端裁剪授权详情。"""
        async with self.factory() as session:
            kb = await self._controlled_library(session, scope, kb_id)
            await self.knowledge.require_library_action(session, scope, kb, "manage")
            ceiling = offset + limit
            controls = await session.execute(
                select(DocumentControlEvent, KnowledgeDocument.name, User.display_name)
                .join(KnowledgeDocument, KnowledgeDocument.id == DocumentControlEvent.document_id)
                .join(User, User.id == DocumentControlEvent.actor_id)
                .where(DocumentControlEvent.workspace_id == scope.workspace_id, KnowledgeDocument.kb_id == kb_id)
                .order_by(DocumentControlEvent.occurred_at.desc(), DocumentControlEvent.id.desc())
                .limit(ceiling)
            )
            documents = select(KnowledgeDocument.id).where(
                KnowledgeDocument.kb_id == kb_id,
                KnowledgeDocument.workspace_id == scope.workspace_id,
            )
            group_ids = set(
                await session.scalars(
                    select(KnowledgeLibraryGrant.subject_id).where(
                        KnowledgeLibraryGrant.kb_id == kb_id,
                        KnowledgeLibraryGrant.subject_type == "group",
                    )
                )
            )
            if kb.control_group_id:
                group_ids.add(kb.control_group_id)
            audits = await session.execute(
                select(KnowledgePermissionAudit, User.display_name, KnowledgeDocument.name)
                .join(User, User.id == KnowledgePermissionAudit.actor_id)
                .outerjoin(KnowledgeDocument, KnowledgeDocument.id == KnowledgePermissionAudit.target_id)
                .where(
                    KnowledgePermissionAudit.workspace_id == scope.workspace_id,
                    or_(
                        KnowledgePermissionAudit.target_id.in_([kb_id, *group_ids]),
                        KnowledgePermissionAudit.target_id.in_(documents),
                    ),
                )
                .order_by(KnowledgePermissionAudit.created_at.desc(), KnowledgePermissionAudit.id.desc())
                .limit(ceiling)
            )
            runs = await session.execute(
                select(KnowledgeIndexRun, KnowledgeDocument.name)
                .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeIndexRun.document_id)
                .where(KnowledgeIndexRun.workspace_id == scope.workspace_id, KnowledgeIndexRun.kb_id == kb_id)
                .order_by(
                    func.coalesce(KnowledgeIndexRun.finished_at, KnowledgeIndexRun.started_at).desc(),
                    KnowledgeIndexRun.id.desc(),
                )
                .limit(ceiling)
            )
            rows = [
                DocumentControlActivityView(
                    id=event.id,
                    category="control",
                    document_id=event.document_id,
                    subject=name,
                    actor_name=actor,
                    event_type=event.event_type,
                    occurred_at=event.occurred_at,
                    comment=event.comment,
                )
                for event, name, actor in controls
            ]
            rows.extend(
                DocumentControlActivityView(
                    id=audit.id,
                    category="permission",
                    document_id=(audit.target_id if name else None),
                    subject=name or kb.name,
                    actor_name=actor,
                    event_type=audit.action,
                    occurred_at=audit.created_at,
                )
                for audit, actor, name in audits
            )
            rows.extend(
                DocumentControlActivityView(
                    id=run.id,
                    category="index",
                    document_id=run.document_id,
                    subject=name,
                    actor_name="索引服务",
                    event_type=run.status,
                    occurred_at=run.finished_at or run.started_at,
                    comment=" · ".join(filter(None, [
                        run.error_code, run.embedding_model, run.visual_model,
                        f"子块上限 {run.max_chunk_characters} / 重叠 {run.overlap_characters}",
                        f"{run.chunk_count} 块" if run.chunk_count is not None else "",
                        f"共 {(run.finished_at-run.started_at).total_seconds():.1f} 秒" if run.finished_at else "",
                        ("向量重建" if (run.details or {}).get("rebuild") else
                         f"解析 {run.details['parse_seconds']} 秒 / 索引 {run.details['index_seconds']} 秒"
                         if run.details and "parse_seconds" in run.details else ""),
                        "待复核：疑似乱码或低置信度" if (run.details or {}).get("review") else "",
                    ])),
                )
                for run, name in runs
            )
            rows.sort(key=lambda item: (item.occurred_at, item.id), reverse=True)
            return rows[offset:ceiling]

    async def inbox(self, scope: ResourceScope) -> DocumentControlInbox:
        """以本人会话读取当前工作空间的审核与签收任务。"""
        async with self.factory() as session:
            await self.knowledge._role(session, scope)
            reviews = await session.execute(
                select(KnowledgeDocument, DocumentControlRevision.expected_current_id)
                .join(DocumentControlRevision, DocumentControlRevision.document_id == KnowledgeDocument.id)
                .join(KnowledgeBase, KnowledgeBase.id == KnowledgeDocument.kb_id)
                .where(self._source_filter(scope), self._library_filter(scope), self._pending_review(scope))
                .where(or_(KnowledgeBase.permissions_revision == 0, library_role(scope.user_id, "reviewer")))
                .order_by(DocumentControlRevision.submitted_at.desc(), KnowledgeDocument.id)
            )
            receipts = await session.execute(
                self._receipts(scope)
                .where(
                    DocumentControlReceipt.user_id == scope.user_id,
                    KnowledgeDocument.is_current.is_(True),
                    DocumentControlReceipt.acknowledged_at.is_(None),
                    DocumentControlReceipt.waived_at.is_(None),
                )
                .order_by(DocumentControlIssue.released_at.desc(), DocumentControlIssue.id)
            )
            reminders = await session.execute(
                select(
                    DocumentControlReminder,
                    KnowledgeDocument,
                    KnowledgeBase,
                    User,
                    DocumentControlRevision.expected_current_id,
                )
                .join(KnowledgeDocument, KnowledgeDocument.id == DocumentControlReminder.document_id)
                .join(KnowledgeBase, KnowledgeBase.id == KnowledgeDocument.kb_id)
                .join(DocumentControlRevision, DocumentControlRevision.document_id == KnowledgeDocument.id)
                .join(User, User.id == DocumentControlReminder.sender_id)
                .where(
                    DocumentControlReminder.workspace_id == scope.workspace_id,
                    DocumentControlReminder.recipient_id == scope.user_id,
                    DocumentControlReminder.read_at.is_(None),
                    self._source_filter(scope),
                    self._library_filter(scope),
                )
                .order_by(DocumentControlReminder.created_at.desc(), DocumentControlReminder.id)
            )
            return DocumentControlInbox(
                reviews=[
                    DocumentControlReviewTask(
                        document_id=doc.id,
                        kb_id=doc.kb_id,
                        name=doc.name,
                        version_number=doc.version_number,
                        expected_current_id=expected_current_id,
                    )
                    for doc, expected_current_id in reviews
                ],
                receipts=[
                    DocumentControlReceiptTask(
                        issue_id=issue.id,
                        document_id=doc.id,
                        kb_id=doc.kb_id,
                        name=doc.name,
                        version_number=doc.version_number,
                        acknowledged_at=receipt.acknowledged_at,
                    )
                    for issue, doc, receipt, _, _ in receipts
                ],
                reminders=[
                    DocumentControlReminderTask(
                        id=reminder.id,
                        task_id=reminder.task_id,
                        document_id=doc.id,
                        kb_id=doc.kb_id,
                        name=doc.name,
                        version_number=doc.version_number,
                        expected_current_id=expected_current_id,
                        sender_name=sender.display_name,
                        reason=reminder.reason,
                        created_at=reminder.created_at,
                    )
                    for reminder, doc, _, sender, expected_current_id in reminders
                ],
            )

    async def remind(self, scope: ResourceScope, document_id: UUID, task_id: UUID, reason: str) -> None:
        """由文控管理员或文件提交者催办当前待办，同一任务两小时限频。"""
        now = datetime.now(UTC)
        async with self.factory.begin() as session:
            kb, doc = await self._locked_document(session, scope, document_id)
            actions = await library_actions(session, kb, scope.user_id, await self.knowledge._role(session, scope))
            if "manage" not in actions and doc.uploaded_by_user_id != scope.user_id:
                raise ApplicationError("KNOWLEDGE_PERMISSION_DENIED", "只有文控管理员或文件提交者可以催办", 403)
            revision = await session.get(DocumentControlRevision, doc.id)
            run = await session.scalar(
                select(DocumentControlApprovalRun)
                .where(
                    DocumentControlApprovalRun.document_id == doc.id,
                    DocumentControlApprovalRun.status == "review",
                )
                .order_by(DocumentControlApprovalRun.round_number.desc())
                .with_for_update()
            )
            task = await session.scalar(
                select(DocumentControlApprovalTask)
                .where(
                    DocumentControlApprovalTask.id == task_id,
                    DocumentControlApprovalTask.document_id == doc.id,
                    DocumentControlApprovalTask.workspace_id == scope.workspace_id,
                    DocumentControlApprovalTask.status == "pending",
                )
                .with_for_update()
            )
            if (
                revision is None
                or revision.status != "review"
                or run is None
                or task is None
                or task.node_index != run.current_node_index
            ):
                raise self._invalid_state()
            recent = await session.scalar(
                select(DocumentControlReminder.id)
                .where(
                    DocumentControlReminder.task_id == task.id,
                    DocumentControlReminder.created_at >= now - timedelta(hours=2),
                )
                .limit(1)
            )
            if recent is not None:
                raise ApplicationError("DOCUMENT_CONTROL_REMINDER_RATE_LIMIT", "该审批待办两小时内已催办", 429)
            reminder = DocumentControlReminder(
                task_id=task.id,
                workspace_id=scope.workspace_id,
                document_id=doc.id,
                sender_id=scope.user_id,
                recipient_id=task.assignee_id,
                reason=reason.strip(),
                created_at=now,
            )
            session.add(reminder)
            self._audit(session, scope, revision, "reminded", now, comment=reason.strip())

    async def mark_reminder_read(self, scope: ResourceScope, reminder_id: UUID) -> None:
        """只允许通知接收人将自己的催办标为已读。"""
        async with self.factory.begin() as session:
            await require_membership(session, scope, write=True)
            reminder = await session.scalar(
                select(DocumentControlReminder)
                .join(KnowledgeDocument, KnowledgeDocument.id == DocumentControlReminder.document_id)
                .join(KnowledgeBase, KnowledgeBase.id == KnowledgeDocument.kb_id)
                .where(
                    DocumentControlReminder.id == reminder_id,
                    DocumentControlReminder.workspace_id == scope.workspace_id,
                    DocumentControlReminder.recipient_id == scope.user_id,
                    self._source_filter(scope),
                    self._library_filter(scope),
                )
                .with_for_update()
            )
            if reminder is None:
                raise ApplicationError("DOCUMENT_CONTROL_REMINDER_NOT_FOUND", "催办通知不存在", 404)
            reminder.read_at = reminder.read_at or datetime.now(UTC)

    async def _controlled_library(
        self,
        session: AsyncSession,
        scope: ResourceScope,
        kb_id: UUID,
        *,
        lock: bool = False,
    ) -> KnowledgeBase:
        """解析受控库，必要时持有所有版本写入共用的库行锁。"""
        kb = await self.knowledge._kb(session, scope, kb_id, lock=lock)
        self.knowledge._require_read(kb, scope)
        if kb.backend != "native" or kb.control_kind not in CONTROL_KINDS:
            raise ApplicationError("DOCUMENT_CONTROL_NOT_FOUND", "受控库不存在", 404)
        if kb.status != "ready" or kb.migration_phase is not None:
            raise ApplicationError("DOCUMENT_CONTROL_NOT_READY", "受控库暂不可用", 409)
        return kb

    async def _locked_document(
        self,
        session: AsyncSession,
        scope: ResourceScope,
        document_id: UUID,
        *,
        action: KnowledgeLibraryAction = "read",
    ) -> tuple[KnowledgeBase, KnowledgeDocument]:
        """按先库后文档顺序加锁，锁后复核身份、内容权限和原件状态。"""
        await require_membership(session, scope, write=True)
        original = await self.knowledge._document(session, scope, document_id)
        kb = await self._controlled_library(session, scope, original.kb_id, lock=True)
        active_actor = await session.scalar(
            self._active_members(scope, kb)
            .where(User.id == scope.user_id)
            .with_for_update(read=True, of=(User, WorkspaceMembership))
        )
        if active_actor is None:
            raise ApplicationError("WORKSPACE_ACCESS_DENIED", "无权访问该工作空间", 403)
        await require_membership(session, scope, write=True)
        await self.knowledge.require_library_action(session, scope, kb, action)
        doc = await session.scalar(
            select(KnowledgeDocument)
            .where(
                KnowledgeDocument.id == document_id,
                KnowledgeDocument.kb_id == kb.id,
                self._source_filter(scope),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if doc is None:
            raise ApplicationError("DOCUMENT_NOT_FOUND", "文档不存在", 404)
        if action == "contribute":
            await self.knowledge._require_document_read(session, scope, kb, doc)
        return kb, doc

    async def _validate_people(
        self,
        session: AsyncSession,
        scope: ResourceScope,
        kb: KnowledgeBase,
        doc: KnowledgeDocument,
        users: set[UUID],
        *,
        reviewers: bool = False,
    ) -> None:
        """确认指定成员在本空间仍有效，且已有该文件的读取权限。"""
        statement = self._active_members(scope, kb, reviewers=reviewers).where(User.id.in_(users)).order_by(User.id)
        # 防止送审或发行提交前，成员资格被并发撤销。
        available = set(await session.scalars(statement.with_for_update(read=True, of=(User, WorkspaceMembership))))
        if available != users:
            raise ApplicationError("DOCUMENT_CONTROL_MEMBERS_INVALID", "请选择当前受控库内的有效成员", 422)
        if doc.restricted:
            readers = set(
                await session.scalars(
                    select(KnowledgeDocumentGrant.user_id).where(
                        KnowledgeDocumentGrant.document_id == (doc.version_root_id or doc.id),
                        KnowledgeDocumentGrant.workspace_id == scope.workspace_id,
                        KnowledgeDocumentGrant.user_id.in_(users),
                    )
                )
            )
            if readers != users:
                raise ApplicationError("DOCUMENT_CONTROL_MEMBERS_INVALID", "指定成员缺少该文件的读取权限", 422)

    @staticmethod
    async def _current(session: AsyncSession, doc: KnowledgeDocument) -> KnowledgeDocument | None:
        """在库行锁内查找逻辑文档的当前生效版本。"""
        root = doc.version_root_id or doc.id
        current: KnowledgeDocument | None = await session.scalar(
            select(KnowledgeDocument).where(
                KnowledgeDocument.kb_id == doc.kb_id,
                KnowledgeDocument.workspace_id == doc.workspace_id,
                KnowledgeDocument.is_current.is_(True),
                or_(KnowledgeDocument.id == root, KnowledgeDocument.version_root_id == root),
            )
        )
        return current

    @staticmethod
    def _audit(
        session: AsyncSession,
        scope: ResourceScope,
        revision: DocumentControlRevision,
        event_type: DocumentControlEventType,
        occurred_at: datetime,
        *,
        issue_id: UUID | None = None,
        reviewer_id: UUID | None = None,
        comment: str | None = None,
    ) -> None:
        """将本次状态变更和当时的审批上下文追加到同一事务。"""
        event_comment = comment
        if event_comment is None and event_type in ("approved", "returned"):
            event_comment = revision.comment
        session.add(
            DocumentControlEvent(
                document_id=revision.document_id,
                workspace_id=scope.workspace_id,
                actor_id=scope.user_id,
                event_type=event_type,
                occurred_at=occurred_at,
                reviewer_id=reviewer_id or revision.reviewer_id,
                expected_current_id=revision.expected_current_id,
                candidate_sha256=revision.candidate_sha256,
                issue_id=issue_id,
                comment=event_comment,
            )
        )

    @staticmethod
    def _require_candidate_snapshot(revision: DocumentControlRevision, doc: KnowledgeDocument) -> None:
        """原件指纹有变化时保留原审批状态，要求以新物理版本办理。"""
        if revision.candidate_sha256 != doc.sha256:
            raise ApplicationError(
                "DOCUMENT_CONTROL_SNAPSHOT_MISMATCH",
                "原件与送审时的版本不一致，请核对原件并上传新版本送审",
                409,
            )

    async def submit(
        self, scope: ResourceScope, document_id: UUID, reviewer_id: UUID | None, *, idempotency_key: UUID | None = None,
    ) -> None:
        """冻结候选原件并按库模板创建新审批轮次及首节点待办。"""
        async with self.factory.begin() as session:
            kb, doc = await self._locked_document(session, scope, document_id, action="contribute")
            if doc.enforce_edit_baseline and doc.uploaded_by_user_id != scope.user_id:
                raise ApplicationError("DOCUMENT_CONTROL_OWNER_REQUIRED", "请由工作稿负责人送审", 403)
            write = DocumentWrite(scope, document_id, idempotency_key, "submit", {
                "reviewer_id": str(reviewer_id) if reviewer_id else None,
            })
            if await write.replayed(session):
                return
            write.record(session)
            if doc.published_at is not None or doc.is_current:
                raise self._invalid_state()
            revision = await session.get(DocumentControlRevision, doc.id)
            if revision is not None:
                self._require_candidate_snapshot(revision, doc)
                if revision.status not in ("returned", "review"):
                    raise self._invalid_state()
            if doc.status != "failed" and (doc.status != "ready" or doc.active_run_id is None):
                raise ApplicationError("DOCUMENT_VERSION_NOT_READY", "原件尚未保存，暂不能送审", 409)

            configured = _stored_settings(kb)
            if configured is not None and configured.publish_mode == "direct":
                nodes: list[dict[str, Any]] = []
                reviewer_ids: set[UUID] = set()
            elif configured is not None:
                nodes = [node.model_dump(mode="python") for node in configured.nodes]
                reviewer_ids = {user_id for node in configured.nodes for user_id in node.reviewer_ids}
            elif reviewer_id is not None:
                nodes = [{"name": "审批", "decision_mode": "all", "reviewer_ids": [reviewer_id], "due_hours": None}]
                reviewer_ids = {reviewer_id}
            else:
                raise ApplicationError(
                    "DOCUMENT_CONTROL_TEMPLATE_REQUIRED",
                    "请先配置审批流程或在提交时指定审批人",
                    422,
                )

            editors = {UUID(value) for value in doc.editor_user_ids}
            if (
                scope.user_id in reviewer_ids
                or doc.uploaded_by_user_id in reviewer_ids
                or editors.intersection(reviewer_ids)
            ):
                raise ApplicationError("DOCUMENT_CONTROL_SELF_REVIEW", "本轮编制人或送审人不能担任审核人", 422)
            if reviewer_ids:
                await self._validate_people(session, scope, kb, doc, reviewer_ids, reviewers=True)

            if revision is not None and revision.status == "review":
                active_run = await session.scalar(
                    select(DocumentControlApprovalRun)
                    .where(
                        DocumentControlApprovalRun.document_id == doc.id,
                        DocumentControlApprovalRun.status == "review",
                    )
                    .with_for_update()
                )
                if active_run is not None:
                    pending = set(
                        await session.scalars(
                            select(DocumentControlApprovalTask.assignee_id).where(
                                DocumentControlApprovalTask.run_id == active_run.id,
                                DocumentControlApprovalTask.node_index == active_run.current_node_index,
                                DocumentControlApprovalTask.status == "pending",
                            )
                        )
                    )
                    if pending == reviewer_ids:
                        return
                    raise self._invalid_state()
                if revision.reviewer_id == reviewer_id:
                    return
                raise self._invalid_state()

            current = await self._current(session, doc)
            current_id = current.id if current is not None else None
            if revision is not None and current_id != revision.expected_current_id:
                raise self._baseline_conflict()
            if doc.enforce_edit_baseline and current_id != doc.edit_baseline_id:
                raise self._baseline_conflict()
            if current is not None and current.version_number >= doc.version_number:
                raise self._baseline_conflict()

            now = datetime.now(UTC)
            if revision is None:
                revision = DocumentControlRevision(
                    document_id=doc.id,
                    workspace_id=scope.workspace_id,
                    candidate_sha256=doc.sha256,
                )
                session.add(revision)
            revision.status = "approved" if configured is not None and configured.publish_mode == "direct" else "review"
            revision.reviewer_id = next(iter(nodes[0]["reviewer_ids"])) if nodes else None
            revision.comment = ""
            revision.expected_current_id = current_id
            revision.submitted_at = now
            revision.decided_at = now if revision.status == "approved" else None
            await session.flush()

            previous_round = (
                await session.scalar(
                    select(func.max(DocumentControlApprovalRun.round_number)).where(
                        DocumentControlApprovalRun.document_id == doc.id,
                    )
                )
                or 0
            )
            run_id = uuid4()
            snapshot = _approval_template_snapshot(configured, nodes)
            session.add(
                DocumentControlApprovalRun(
                    id=run_id,
                    document_id=doc.id,
                    workspace_id=scope.workspace_id,
                    round_number=previous_round + 1,
                    status="approved" if revision.status == "approved" else "review",
                    template_snapshot=snapshot,
                    current_node_index=0,
                    state_version=1,
                    expected_current_id=current_id,
                    candidate_sha256=doc.sha256,
                    submitted_at=now,
                    decided_at=now if revision.status == "approved" else None,
                )
            )
            await session.flush()
            if nodes:
                first = nodes[0]
                due_hours = first["due_hours"]
                due_at = now + timedelta(hours=due_hours) if isinstance(due_hours, int) else None
                session.add_all(
                    DocumentControlApprovalTask(
                        run_id=run_id,
                        workspace_id=scope.workspace_id,
                        document_id=doc.id,
                        node_index=0,
                        node_name=str(first["name"]),
                        decision_mode=str(first["decision_mode"]),
                        assignee_id=person_id,
                        status="pending",
                        comment="",
                        assigned_at=now,
                        due_at=due_at,
                    )
                    for person_id in first["reviewer_ids"]
                )
            self._audit(session, scope, revision, "submitted", now)
            if revision.status == "approved" and nodes:
                self._audit(session, scope, revision, "approved", now)

    async def decide(
        self,
        scope: ResourceScope,
        document_id: UUID,
        decision: ReviewDecision,
        comment: str,
        expected_state_version: int | None = None,
    ) -> None:
        """记录当前节点的个人决定，并按会签/或签规则推进审批轮次。"""
        async with self.factory.begin() as session:
            kb, doc = await self._locked_document(session, scope, document_id, action="review")
            revision = await session.get(DocumentControlRevision, doc.id)
            run = await session.scalar(
                select(DocumentControlApprovalRun)
                .where(
                    DocumentControlApprovalRun.document_id == doc.id,
                    DocumentControlApprovalRun.status == "review",
                )
                .order_by(DocumentControlApprovalRun.round_number.desc())
                .with_for_update()
            )
            if run is not None:
                if expected_state_version is not None and run.state_version != expected_state_version:
                    raise ApplicationError("DOCUMENT_CONTROL_STALE_STATE", "流程已更新，请刷新后再处理", 409)
                if revision is None or run.candidate_sha256 != doc.sha256:
                    raise ApplicationError("DOCUMENT_CONTROL_SNAPSHOT_MISMATCH", "送审原件已变化，请重新送审", 409)
                if decision == "return" and not comment.strip():
                    raise ApplicationError("DOCUMENT_CONTROL_RETURN_REASON_REQUIRED", "退回时必须填写原因", 422)
                task = await session.scalar(
                    select(DocumentControlApprovalTask)
                    .where(
                        DocumentControlApprovalTask.run_id == run.id,
                        DocumentControlApprovalTask.node_index == run.current_node_index,
                        DocumentControlApprovalTask.assignee_id == scope.user_id,
                        DocumentControlApprovalTask.status == "pending",
                    )
                    .with_for_update()
                )
                if (
                    task is None
                    or doc.uploaded_by_user_id == scope.user_id
                    or str(scope.user_id) in doc.editor_user_ids
                ):
                    raise ApplicationError("DOCUMENT_NOT_FOUND", "文档不存在", 404)
                now = datetime.now(UTC)
                task.status = "approved" if decision == "approve" else "returned"
                task.comment = comment
                task.decided_at = now
                if decision == "return":
                    run.status = "returned"
                    run.decided_at = now
                    revision.status = "returned"
                    revision.comment = comment
                    revision.decided_at = now
                    await session.execute(
                        update(DocumentControlApprovalTask)
                        .where(
                            DocumentControlApprovalTask.run_id == run.id,
                            DocumentControlApprovalTask.status == "pending",
                        )
                        .values(status="closed", decided_at=now)
                    )
                    run.state_version += 1
                    self._audit(session, scope, revision, "returned", now)
                    return

                node_tasks = list(
                    await session.scalars(
                        select(DocumentControlApprovalTask)
                        .where(
                            DocumentControlApprovalTask.run_id == run.id,
                            DocumentControlApprovalTask.node_index == run.current_node_index,
                        )
                        .with_for_update()
                    )
                )
                mode = task.decision_mode
                passed = (
                    any(row.status == "approved" for row in node_tasks)
                    if mode == "any"
                    else all(row.status == "approved" for row in node_tasks)
                )
                if not passed:
                    run.state_version += 1
                    return
                await session.execute(
                    update(DocumentControlApprovalTask)
                    .where(
                        DocumentControlApprovalTask.run_id == run.id,
                        DocumentControlApprovalTask.node_index == run.current_node_index,
                        DocumentControlApprovalTask.status == "pending",
                    )
                    .values(status="closed", decided_at=now)
                )
                nodes = run.template_snapshot.get("nodes", [])
                next_index = run.current_node_index + 1
                if next_index < len(nodes):
                    next_node = nodes[next_index]
                    due_hours = next_node.get("due_hours")
                    due_at = now + timedelta(hours=due_hours) if isinstance(due_hours, int) else None
                    run.current_node_index = next_index
                    revision.reviewer_id = UUID(str(next(iter(next_node["reviewer_ids"]))))
                    revision.comment = ""
                    revision.decided_at = None
                    session.add_all(
                        DocumentControlApprovalTask(
                            run_id=run.id,
                            workspace_id=scope.workspace_id,
                            document_id=doc.id,
                            node_index=next_index,
                            node_name=next_node["name"],
                            decision_mode=next_node["decision_mode"],
                            assignee_id=UUID(str(person_id)),
                            status="pending",
                            comment="",
                            assigned_at=now,
                            due_at=due_at,
                        )
                        for person_id in next_node["reviewer_ids"]
                    )
                    run.state_version += 1
                    return
                run.status = "approved"
                run.decided_at = now
                revision.status = "approved"
                revision.comment = comment
                revision.decided_at = now
                run.state_version += 1
                self._audit(session, scope, revision, "approved", now)
                if run.template_snapshot.get("release_mode") == "after_approval":
                    publisher_id = run.template_snapshot.get("auto_release_actor_id")
                    recipient_ids = run.template_snapshot.get("auto_release_recipient_ids", [])
                    if publisher_id:
                        session.add(
                            DocumentControlReleaseSchedule(
                                document_id=doc.id,
                                workspace_id=scope.workspace_id,
                                requested_by=UUID(str(publisher_id)),
                                scheduled_at=now,
                                recipient_ids=[str(value) for value in recipient_ids],
                                expected_current_id=revision.expected_current_id,
                                candidate_sha256=revision.candidate_sha256,
                            )
                        )
                return
            if (
                revision is None
                or revision.reviewer_id != scope.user_id
                or doc.uploaded_by_user_id == scope.user_id
                or str(scope.user_id) in doc.editor_user_ids
            ):
                raise ApplicationError("DOCUMENT_NOT_FOUND", "文档不存在", 404)
            self._require_candidate_snapshot(revision, doc)
            new_status: Literal["approved", "returned"] = "approved" if decision == "approve" else "returned"
            if revision.status == new_status and revision.comment == comment:
                return
            if revision.status != "review" or doc.published_at is not None or doc.is_current:
                raise self._invalid_state()
            if decision == "approve":
                current = await self._current(session, doc)
                if (current.id if current is not None else None) != revision.expected_current_id:
                    raise self._baseline_conflict()
            revision.status = new_status
            revision.comment = comment
            revision.decided_at = datetime.now(UTC)
            self._audit(session, scope, revision, new_status, revision.decided_at)

    async def reassign(
        self,
        scope: ResourceScope,
        document_id: UUID,
        task_id: UUID,
        assignee_id: UUID,
        reason: str,
        expected_state_version: int,
    ) -> None:
        """仅由库管理员将当前待办改派给有效且未参与编制的成员。"""
        async with self.factory.begin() as session:
            kb, doc = await self._locked_document(session, scope, document_id, action="manage")
            role = await self.knowledge._role(session, scope)
            actions = await library_actions(session, kb, scope.user_id, role)
            if "manage" not in actions:
                raise ApplicationError("KNOWLEDGE_PERMISSION_DENIED", "只有知识库管理员可以改派审批人", 403)
            run = await session.scalar(
                select(DocumentControlApprovalRun)
                .where(DocumentControlApprovalRun.document_id == doc.id, DocumentControlApprovalRun.status == "review")
                .order_by(DocumentControlApprovalRun.round_number.desc())
                .with_for_update()
            )
            if run is None or run.state_version != expected_state_version:
                raise ApplicationError("DOCUMENT_CONTROL_STALE_STATE", "流程已更新，请刷新后再改派", 409)
            task = await session.scalar(
                select(DocumentControlApprovalTask)
                .where(
                    DocumentControlApprovalTask.id == task_id,
                    DocumentControlApprovalTask.run_id == run.id,
                    DocumentControlApprovalTask.node_index == run.current_node_index,
                    DocumentControlApprovalTask.status == "pending",
                )
                .with_for_update()
            )
            if task is None:
                raise self._invalid_state()
            if assignee_id in {doc.uploaded_by_user_id, *(UUID(value) for value in doc.editor_user_ids)}:
                raise ApplicationError("DOCUMENT_CONTROL_SELF_REVIEW", "编制人不能担任审核人", 422)
            await self._validate_people(session, scope, kb, doc, {assignee_id}, reviewers=True)
            previous_assignee_id = task.assignee_id
            if previous_assignee_id == assignee_id:
                raise ApplicationError("DOCUMENT_CONTROL_REASSIGNMENT_NOOP", "新审批人与当前审批人相同", 422)
            now = datetime.now(UTC)
            task.assignee_id = assignee_id
            # 替换整个 JSON 值才能让 ORM 记录改派后的快照，避免刷新后仍显示原处理人。
            nodes = list(run.template_snapshot["nodes"])
            node = nodes[run.current_node_index]
            reviewer_ids = [
                str(assignee_id) if UUID(str(person_id)) == previous_assignee_id else str(person_id)
                for person_id in node["reviewer_ids"]
            ]
            nodes[run.current_node_index] = {**node, "reviewer_ids": reviewer_ids}
            run.template_snapshot = {**run.template_snapshot, "nodes": nodes}
            revision = await session.get(DocumentControlRevision, doc.id)
            if revision is not None and revision.reviewer_id == previous_assignee_id:
                revision.reviewer_id = assignee_id
            session.add(
                DocumentControlApprovalReassignment(
                    run_id=run.id,
                    workspace_id=scope.workspace_id,
                    task_id=task.id,
                    actor_id=scope.user_id,
                    previous_assignee_id=previous_assignee_id,
                    new_assignee_id=assignee_id,
                    reason=reason.strip(),
                    occurred_at=now,
                )
            )
            if revision is not None:
                self._audit(
                    session,
                    scope,
                    revision,
                    "reassigned",
                    now,
                    reviewer_id=assignee_id,
                    comment=f"审批人改派原因：{reason.strip()}",
                )
            run.state_version += 1

    async def release(
        self,
        scope: ResourceScope,
        document_id: UUID,
        recipient_ids: list[UUID],
        scheduled_at: datetime | None = None,
        *,
        schedule_id: UUID | None = None,
        idempotency_key: UUID | None = None,
    ) -> None:
        """原子切换现行版并写入发行与收件记录。"""
        recipients = set(recipient_ids)
        async with self.factory.begin() as session:
            kb, doc = await self._locked_document(session, scope, document_id, action="publish")
            write = DocumentWrite(scope, document_id, idempotency_key, "release", {
                "recipient_ids": sorted(str(person) for person in recipients),
                "scheduled_at": scheduled_at.isoformat() if scheduled_at else None,
            })
            if await write.replayed(session):
                return
            write.record(session)
            revision = await session.get(DocumentControlRevision, doc.id)
            if revision is None:
                raise self._invalid_state()
            self._require_candidate_snapshot(revision, doc)
            if revision.status in ("released", "superseded"):
                issued_recipients = set(
                    await session.scalars(
                        select(DocumentControlReceipt.user_id)
                        .join(DocumentControlIssue)
                        .where(DocumentControlIssue.document_id == doc.id)
                    )
                )
                if issued_recipients == recipients:
                    return
                raise self._invalid_state()
            if revision.status != "approved" or doc.published_at is not None or doc.is_current:
                raise self._invalid_state()
            if doc.status != "failed" and (doc.status != "ready" or doc.active_run_id is None):
                raise ApplicationError("DOCUMENT_VERSION_NOT_READY", "原件尚未保存，暂不能发布", 409)
            approval_run = await session.scalar(
                select(DocumentControlApprovalRun)
                .where(
                    DocumentControlApprovalRun.document_id == doc.id,
                    DocumentControlApprovalRun.status == "approved",
                )
                .order_by(DocumentControlApprovalRun.round_number.desc())
                .with_for_update()
            )
            settings = (
                DocumentControlSettings.model_validate(approval_run.template_snapshot)
                if approval_run is not None
                else None
            )
            if settings and settings.require_acknowledgment and not recipients:
                raise ApplicationError("DOCUMENT_CONTROL_RECEIPT_REQUIRED", "此库要求指定至少一位签收人", 422)
            if settings and settings.require_publisher_distinct:
                reviewer_ids = {UUID(str(person_id)) for node in settings.nodes for person_id in node.reviewer_ids}
                if scope.user_id in reviewer_ids:
                    raise ApplicationError("DOCUMENT_CONTROL_PUBLISHER_CONFLICT", "审批人不能发布自己审批的版本", 403)
            if recipients:
                await self._validate_people(session, scope, kb, doc, recipients)
            current = await self._current(session, doc)
            if (current.id if current is not None else None) != revision.expected_current_id:
                raise self._baseline_conflict()
            active_schedule = await session.scalar(
                select(DocumentControlReleaseSchedule)
                .where(
                    DocumentControlReleaseSchedule.document_id == doc.id,
                    DocumentControlReleaseSchedule.status.in_(("queued", "processing")),
                )
                .with_for_update()
            )
            if active_schedule is not None:
                if active_schedule.status == "processing" and active_schedule.id != schedule_id:
                    raise ApplicationError("DOCUMENT_CONTROL_SCHEDULE_PROCESSING", "预约发布正在执行，请稍后刷新", 409)
                if active_schedule.status == "queued":
                    active_schedule.status = "cancelled"
                    active_schedule.error_code = "DOCUMENT_CONTROL_SCHEDULE_REPLACED"
            if scheduled_at is not None:
                if scheduled_at.tzinfo is None or scheduled_at.utcoffset() is None:
                    raise ApplicationError("DOCUMENT_CONTROL_SCHEDULE_TIME_INVALID", "预约生效时间必须包含时区", 422)
                configured = _stored_settings(kb)
                if settings and not settings.allow_scheduled_release:
                    raise ApplicationError("DOCUMENT_CONTROL_SCHEDULING_DISABLED", "此流程不允许预约生效", 422)
                if configured and not configured.allow_scheduled_release:
                    raise ApplicationError("DOCUMENT_CONTROL_SCHEDULING_DISABLED", "此库不允许预约生效", 422)
                now = datetime.now(UTC)
                scheduled_utc = scheduled_at.astimezone(UTC)
                if scheduled_utc <= now:
                    raise ApplicationError("DOCUMENT_CONTROL_SCHEDULE_TIME_INVALID", "预约时间必须晚于当前时间", 422)
                session.add(
                    DocumentControlReleaseSchedule(
                        document_id=doc.id,
                        workspace_id=scope.workspace_id,
                        requested_by=scope.user_id,
                        scheduled_at=scheduled_utc,
                        recipient_ids=[str(user_id) for user_id in sorted(recipients)],
                        expected_current_id=revision.expected_current_id,
                        candidate_sha256=doc.sha256,
                    )
                )
                return
            now = datetime.now(UTC)
            if current is not None:
                previous = await session.get(DocumentControlRevision, current.id)
                if (
                    current.version_number >= doc.version_number
                    or current.published_at is None
                    or previous is None
                    or previous.status != "released"
                ):
                    raise self._baseline_conflict()
                previous.status = "superseded"
                current.is_current = False
                current.updated_at = now
                # 先取消现行指针，避免部分唯一索引拒绝同一事务内的新指针。
                await session.flush()
            doc.is_current = True
            doc.published_at = now
            doc.updated_at = now
            kb.updated_at = now
            revision.status = "released"
            if approval_run is not None:
                approval_run.status = "released"
                approval_run.state_version += 1
            issue_id = uuid4()
            previous_batch = await session.scalar(
                select(func.max(DocumentControlIssue.batch_number)).where(DocumentControlIssue.document_id == doc.id)
            )
            session.add(
                DocumentControlIssue(
                    id=issue_id,
                    document_id=doc.id,
                    workspace_id=scope.workspace_id,
                    batch_number=(previous_batch or 0) + 1,
                    released_at=now,
                )
            )
            # 无 ORM 关系，先写发行确保签收行外键在插入时已存在。
            await session.flush()
            session.add_all(
                DocumentControlReceipt(issue_id=issue_id, user_id=user_id, workspace_id=scope.workspace_id)
                for user_id in recipients
            )
            self._audit(session, scope, revision, "released" if current is None else "replaced", now, issue_id=issue_id)

    async def run_due_release_once(self) -> bool:
        """领取一条到期预约，失败留痕，崩溃后可在租约过期后重试。"""
        now = datetime.now(UTC)
        async with self.factory.begin() as session:
            schedule = await session.scalar(
                select(DocumentControlReleaseSchedule)
                .where(
                    or_(
                        and_(
                            DocumentControlReleaseSchedule.status == "queued",
                            DocumentControlReleaseSchedule.scheduled_at <= now,
                        ),
                        and_(
                            DocumentControlReleaseSchedule.status == "processing",
                            DocumentControlReleaseSchedule.claimed_at < now - timedelta(minutes=5),
                        ),
                    )
                )
                .order_by(DocumentControlReleaseSchedule.scheduled_at, DocumentControlReleaseSchedule.id)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if schedule is None:
                return False
            schedule.status = "processing"
            schedule.claimed_at = now
            schedule_id = schedule.id
            workspace_id = schedule.workspace_id
            requested_by = schedule.requested_by
            document_id = schedule.document_id
            recipient_ids = [UUID(value) for value in schedule.recipient_ids]
            revision = await session.get(DocumentControlRevision, schedule.document_id)
            document = await session.get(KnowledgeDocument, schedule.document_id)
            if (
                revision is None
                or document is None
                or schedule.candidate_sha256 != document.sha256
                or schedule.candidate_sha256 != revision.candidate_sha256
                or schedule.expected_current_id != revision.expected_current_id
            ):
                schedule.status = "failed"
                schedule.error_code = "DOCUMENT_CONTROL_SNAPSHOT_MISMATCH"
                schedule.executed_at = now
                return True
        try:
            await self.release(
                ResourceScope(requested_by, workspace_id),
                document_id,
                recipient_ids,
                schedule_id=schedule_id,
            )
        except ApplicationError as exc:
            async with self.factory.begin() as session:
                row = await session.get(DocumentControlReleaseSchedule, schedule_id, with_for_update=True)
                if row is not None:
                    row.status = "failed"
                    row.error_code = exc.code
                    row.executed_at = datetime.now(UTC)
            return True
        except Exception as exc:
            async with self.factory.begin() as session:
                row = await session.get(DocumentControlReleaseSchedule, schedule_id, with_for_update=True)
                if row is not None:
                    row.status = "failed"
                    row.error_code = "DOCUMENT_CONTROL_RELEASE_FAILED"
                    row.executed_at = datetime.now(UTC)
            logger.exception("document_control_scheduled_release_failed", extra={"error_type": type(exc).__name__})
            return True
        async with self.factory.begin() as session:
            row = await session.get(DocumentControlReleaseSchedule, schedule_id, with_for_update=True)
            if row is not None:
                row.status = "released"
                row.error_code = None
                row.executed_at = datetime.now(UTC)
        return True

    async def acknowledge(self, scope: ResourceScope, issue_id: UUID) -> None:
        """仅签收本人的现行发行，重复签收保留首次时间。"""
        async with self.factory.begin() as session:
            await require_membership(session, scope, write=True)
            document_id = await session.scalar(
                select(DocumentControlIssue.document_id)
                .join(DocumentControlReceipt)
                .where(
                    DocumentControlIssue.id == issue_id,
                    DocumentControlIssue.workspace_id == scope.workspace_id,
                    DocumentControlReceipt.user_id == scope.user_id,
                )
            )
            if document_id is None:
                raise ApplicationError("DOCUMENT_CONTROL_ISSUE_NOT_FOUND", "收文不存在", 404)
            _, doc = await self._locked_document(session, scope, document_id)
            revision = await session.get(DocumentControlRevision, doc.id)
            if not doc.is_current or doc.published_at is None or revision is None or revision.status != "released":
                raise self._invalid_state()
            self._require_candidate_snapshot(revision, doc)
            receipt = await session.get(DocumentControlReceipt, (issue_id, scope.user_id))
            if receipt is None:
                raise ApplicationError("DOCUMENT_CONTROL_ISSUE_NOT_FOUND", "收文不存在", 404)
            if receipt.waived_at is not None:
                raise ApplicationError("DOCUMENT_CONTROL_RECEIPT_WAIVED", "此收件已免签", 409)
            if receipt.acknowledged_at is None:
                receipt.acknowledged_at = datetime.now(UTC)
                self._audit(session, scope, revision, "acknowledged", receipt.acknowledged_at, issue_id=issue_id)

    async def resend(
        self,
        scope: ResourceScope,
        document_id: UUID,
        recipient_ids: list[UUID],
        reason: str,
    ) -> None:
        """追加新签收批次，只能补发给尚未收到该文档的成员。"""
        recipients = set(recipient_ids)
        async with self.factory.begin() as session:
            kb, doc = await self._locked_document(session, scope, document_id, action="publish")
            revision = await session.get(DocumentControlRevision, doc.id)
            if revision is None or revision.status not in ("released", "superseded"):
                raise self._invalid_state()
            self._require_candidate_snapshot(revision, doc)
            if not recipients:
                raise ApplicationError("DOCUMENT_CONTROL_MEMBERS_INVALID", "至少选择一位补发对象", 422)
            already_issued = set(
                await session.scalars(
                    select(DocumentControlReceipt.user_id)
                    .join(DocumentControlIssue)
                    .where(DocumentControlIssue.document_id == doc.id)
                )
            )
            if recipients.intersection(already_issued):
                raise ApplicationError("DOCUMENT_CONTROL_RECIPIENT_DUPLICATE", "补发名单包含已收到文件的成员", 422)
            await self._validate_people(session, scope, kb, doc, recipients)
            previous_batch = await session.scalar(
                select(func.max(DocumentControlIssue.batch_number)).where(DocumentControlIssue.document_id == doc.id)
            )
            batch_number = (previous_batch or 0) + 1
            now = datetime.now(UTC)
            issue_id = uuid4()
            session.add(
                DocumentControlIssue(
                    id=issue_id,
                    document_id=doc.id,
                    workspace_id=scope.workspace_id,
                    batch_number=batch_number,
                    batch_reason=reason.strip(),
                    released_at=now,
                )
            )
            await session.flush()
            session.add_all(
                DocumentControlReceipt(issue_id=issue_id, user_id=user_id, workspace_id=scope.workspace_id)
                for user_id in recipients
            )
            self._audit(
                session,
                scope,
                revision,
                "resent",
                now,
                issue_id=issue_id,
                comment=f"第 {batch_number} 批补发：{reason.strip()}",
            )

    async def waive_receipt(self, scope: ResourceScope, issue_id: UUID, user_id: UUID, reason: str) -> None:
        """由发布管理者记录某位收件人的免签原因，免签不计为实际签收。"""
        async with self.factory.begin() as session:
            document_id = await session.scalar(
                select(DocumentControlIssue.document_id).where(
                    DocumentControlIssue.id == issue_id,
                    DocumentControlIssue.workspace_id == scope.workspace_id,
                )
            )
            if document_id is None:
                raise ApplicationError("DOCUMENT_CONTROL_ISSUE_NOT_FOUND", "发行批次不存在", 404)
            _, doc = await self._locked_document(session, scope, document_id, action="publish")
            revision = await session.get(DocumentControlRevision, doc.id)
            if revision is None:
                raise self._invalid_state()
            receipt = await session.get(DocumentControlReceipt, (issue_id, user_id), with_for_update=True)
            if receipt is None:
                raise ApplicationError("DOCUMENT_CONTROL_RECEIPT_NOT_FOUND", "该批次没有此收件人", 404)
            if receipt.acknowledged_at is not None:
                raise ApplicationError("DOCUMENT_CONTROL_RECEIPT_ALREADY_ACKNOWLEDGED", "已签收的记录不能改为免签", 409)
            if receipt.waived_at is not None:
                return
            now = datetime.now(UTC)
            receipt.waived_at = now
            receipt.waived_by = scope.user_id
            receipt.waiver_reason = reason.strip()
            self._audit(
                session,
                scope,
                revision,
                "waived",
                now,
                issue_id=issue_id,
                comment=f"收件人 {user_id} 免签：{reason.strip()}",
            )

    @staticmethod
    def _invalid_state() -> ApplicationError:
        """版本状态不支持此操作时保持原状态。"""
        return ApplicationError("DOCUMENT_CONTROL_STATE_CONFLICT", "当前文控状态不允许此操作", 409)

    @staticmethod
    def _baseline_conflict() -> ApplicationError:
        """拒绝基于已经被替换的版本签发。"""
        return ApplicationError("DOCUMENT_VERSION_CONFLICT", "当前版本已更新，请基于现行版重新提交", 409)
