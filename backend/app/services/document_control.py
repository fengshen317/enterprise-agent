"""受控版本审批、发行和签收，复用知识库的空间与内容权限。"""

from collections import defaultdict
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, Select, and_, false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApplicationError
from app.models.document_control import (
    DocumentControlEvent,
    DocumentControlEventType,
    DocumentControlIssue,
    DocumentControlReceipt,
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
    DocumentControlEventView,
    DocumentControlInbox,
    DocumentControlIssueView,
    DocumentControlMember,
    DocumentControlReceiptTask,
    DocumentControlRecipient,
    DocumentControlReviewTask,
    DocumentControlRevisionView,
    DocumentControlWorkflow,
    ReviewDecision,
)
from app.schemas.knowledge import KnowledgeLibraryAction
from app.services.auth import require_membership
from app.services.knowledge import KnowledgeService
from app.services.knowledge_permissions import library_actions, library_role, library_visible

CONTROL_KINDS = ("department", "project")
UNAVAILABLE_DOCUMENT_STATUSES = ("uploading", "deleting", "delete_failed")
UNRELEASED_STATUSES = ("review", "returned", "approved")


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
        scope: ResourceScope, kb: KnowledgeBase, *, reviewers: bool = False,
    ) -> Select[tuple[UUID, str]]:
        """成员查验和候选名单使用相同的账号、空间和库可见性。"""
        statement = select(User.id, User.display_name).join(WorkspaceMembership).where(
            WorkspaceMembership.workspace_id == scope.workspace_id,
            WorkspaceMembership.status == "active",
            User.status == "active",
        )
        visible = select(KnowledgeBase.id).where(
            KnowledgeBase.id == kb.id, library_visible(WorkspaceMembership.user_id),
        ).correlate(WorkspaceMembership)
        if reviewers:
            visible = visible.where(or_(
                KnowledgeBase.permissions_revision == 0, library_role(WorkspaceMembership.user_id, "reviewer"),
            ))
        return statement.where(visible.exists())

    @staticmethod
    def _revision_filter() -> ColumnElement[bool]:
        """工作流状态和发布指针同时成立时才向工作台展示。"""
        revision = DocumentControlRevision
        doc = KnowledgeDocument
        return or_(
            and_(
                doc.is_current.is_(False), doc.published_at.is_(None),
                or_(revision.document_id.is_(None), revision.status.in_(UNRELEASED_STATUSES)),
            ),
            and_(doc.is_current.is_(True), doc.published_at.is_not(None), revision.status == "released"),
            and_(doc.is_current.is_(False), doc.published_at.is_not(None), revision.status == "superseded"),
        )

    @staticmethod
    def _pending_review(scope: ResourceScope) -> ColumnElement[bool]:
        """普通成员只能看到由本人审核且仍处在待审状态的版本。"""
        return and_(
            DocumentControlRevision.reviewer_id == scope.user_id,
            DocumentControlRevision.status == "review",
            KnowledgeDocument.is_current.is_(False),
            KnowledgeDocument.published_at.is_(None),
        )

    def _receipts(
        self, scope: ResourceScope,
    ) -> Select[tuple[DocumentControlIssue, KnowledgeDocument, DocumentControlReceipt, str]]:
        """发行明细必须能关联到本空间当前可读的合法版本。"""
        return (
            select(DocumentControlIssue, KnowledgeDocument, DocumentControlReceipt, User.display_name)
            .select_from(DocumentControlIssue)
            .join(DocumentControlRevision, DocumentControlRevision.document_id == DocumentControlIssue.document_id)
            .join(KnowledgeDocument, KnowledgeDocument.id == DocumentControlRevision.document_id)
            .join(KnowledgeBase, KnowledgeBase.id == KnowledgeDocument.kb_id)
            .join(DocumentControlReceipt, DocumentControlReceipt.issue_id == DocumentControlIssue.id)
            .join(User, User.id == DocumentControlReceipt.user_id)
            .where(
                self._source_filter(scope), self._library_filter(scope), self._revision_filter(),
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
                    or_(KnowledgeDocument.uploaded_by_user_id == scope.user_id,
                        KnowledgeDocument.editor_user_ids.contains([str(scope.user_id)])),
                )
                revisions = revisions.where(or_(
                    own_work if "contribute" in actions else false(),
                    self._pending_review(scope) if "review" in actions else false(),
                ))
            receipts = self._receipts(scope).where(KnowledgeDocument.kb_id == kb.id)
            members: list[DocumentControlMember] = []
            reviewers: list[DocumentControlMember] = []
            if "contribute" in actions:
                rows = await session.execute(self._active_members(scope, kb, reviewers=True)
                                             .order_by(User.display_name, User.id))
                reviewers = [DocumentControlMember(user_id=user_id, display_name=name) for user_id, name in rows]
            if "publish" in actions:
                rows = await session.execute(self._active_members(scope, kb).order_by(User.display_name, User.id))
                members = [DocumentControlMember(user_id=user_id, display_name=name) for user_id, name in rows]
            else:
                receipts = receipts.where(
                    DocumentControlReceipt.user_id == scope.user_id, KnowledgeDocument.is_current.is_(True),
                )
            revision_rows = (await session.execute(revisions.order_by(
                KnowledgeDocument.created_at.desc(), KnowledgeDocument.id,
            ))).all()
            restricted_roots = {doc.version_root_id or doc.id for doc, _, _ in revision_rows if doc.restricted}
            reader_map: dict[UUID, set[UUID]] = defaultdict(set)
            candidate_ids = {member.user_id for member in reviewers}
            if restricted_roots and candidate_ids:
                readers = await session.execute(select(
                    KnowledgeDocumentGrant.document_id, KnowledgeDocumentGrant.user_id,
                ).where(
                    KnowledgeDocumentGrant.workspace_id == scope.workspace_id,
                    KnowledgeDocumentGrant.document_id.in_(restricted_roots),
                    KnowledgeDocumentGrant.user_id.in_(candidate_ids),
                ))
                for root_id, user_id in readers:
                    reader_map[root_id].add(user_id)
            revision_views = []
            for doc, row, name in revision_rows:
                excluded = {doc.uploaded_by_user_id, *(UUID(value) for value in doc.editor_user_ids)}
                if doc.restricted:
                    excluded.update(candidate_ids - reader_map[doc.version_root_id or doc.id])
                can_submit = "contribute" in actions and (
                    not doc.enforce_edit_baseline or doc.uploaded_by_user_id == scope.user_id
                )
                revision_views.append(DocumentControlRevisionView(
                    document_id=doc.id, status=row.status if row else "draft",
                    reviewer_id=row.reviewer_id if row else None, reviewer_name=name,
                    comment=row.comment if row else "", expected_current_id=row.expected_current_id if row else None,
                    ineligible_reviewer_ids=sorted(excluded), can_submit=can_submit,
                    can_reassign=bool(can_submit and row and row.status == "review"
                                      and row.reviewer_id not in candidate_ids - excluded),
                    submitted_at=row.submitted_at if row else None,
                    decided_at=row.decided_at if row else None,
                ))
            issue_map: dict[UUID, DocumentControlIssueView] = {}
            for issue, _, receipt, name in await session.execute(receipts.order_by(
                DocumentControlIssue.released_at.desc(), DocumentControlIssue.id, User.display_name, User.id,
            )):
                if issue.id not in issue_map:
                    issue_map[issue.id] = DocumentControlIssueView(
                        id=issue.id, document_id=issue.document_id, released_at=issue.released_at, recipients=[],
                    )
                issue_map[issue.id].recipients.append(DocumentControlRecipient(
                    user_id=receipt.user_id, display_name=name, acknowledged_at=receipt.acknowledged_at,
                ))
            return DocumentControlWorkflow(
                revisions=revision_views, members=members, reviewers=reviewers, issues=list(issue_map.values()),
            )

    async def library_events(
        self, scope: ResourceScope, kb_id: UUID, offset: int, limit: int,
    ) -> list[DocumentControlEventView]:
        """只向库管理者返回真实审批与签收事件，按时间倒序分页。"""
        async with self.factory() as session:
            kb = await self._controlled_library(session, scope, kb_id)
            await self.knowledge.require_library_action(session, scope, kb, "manage")
            rows = await session.execute(
                select(DocumentControlEvent, KnowledgeDocument.name, KnowledgeDocument.version_number,
                       User.display_name)
                .join(KnowledgeDocument, KnowledgeDocument.id == DocumentControlEvent.document_id)
                .join(User, User.id == DocumentControlEvent.actor_id)
                .where(DocumentControlEvent.workspace_id == scope.workspace_id, KnowledgeDocument.kb_id == kb_id)
                .order_by(DocumentControlEvent.occurred_at.desc(), DocumentControlEvent.id.desc())
                .offset(offset).limit(limit)
            )
            return [DocumentControlEventView(
                id=event.id, document_id=event.document_id, document_name=name, version_number=version,
                actor_name=actor, event_type=event.event_type, occurred_at=event.occurred_at,
                comment=event.comment,
            ) for event, name, version, actor in rows]

    async def library_activity(
        self, scope: ResourceScope, kb_id: UUID, offset: int, limit: int,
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
                .order_by(DocumentControlEvent.occurred_at.desc(), DocumentControlEvent.id.desc()).limit(ceiling)
            )
            documents = select(KnowledgeDocument.id).where(
                KnowledgeDocument.kb_id == kb_id, KnowledgeDocument.workspace_id == scope.workspace_id,
            )
            group_ids = set(await session.scalars(select(KnowledgeLibraryGrant.subject_id).where(
                KnowledgeLibraryGrant.kb_id == kb_id, KnowledgeLibraryGrant.subject_type == "group",
            )))
            if kb.control_group_id:
                group_ids.add(kb.control_group_id)
            audits = await session.execute(
                select(KnowledgePermissionAudit, User.display_name, KnowledgeDocument.name)
                .join(User, User.id == KnowledgePermissionAudit.actor_id)
                .outerjoin(KnowledgeDocument, KnowledgeDocument.id == KnowledgePermissionAudit.target_id)
                .where(KnowledgePermissionAudit.workspace_id == scope.workspace_id,
                       or_(KnowledgePermissionAudit.target_id.in_([kb_id, *group_ids]),
                           KnowledgePermissionAudit.target_id.in_(documents)))
                .order_by(KnowledgePermissionAudit.created_at.desc(), KnowledgePermissionAudit.id.desc())
                .limit(ceiling)
            )
            runs = await session.execute(
                select(KnowledgeIndexRun, KnowledgeDocument.name)
                .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeIndexRun.document_id)
                .where(KnowledgeIndexRun.workspace_id == scope.workspace_id, KnowledgeIndexRun.kb_id == kb_id)
                .order_by(func.coalesce(KnowledgeIndexRun.finished_at, KnowledgeIndexRun.started_at).desc(),
                          KnowledgeIndexRun.id.desc()).limit(ceiling)
            )
            rows = [DocumentControlActivityView(
                id=event.id, category="control", document_id=event.document_id, subject=name,
                actor_name=actor, event_type=event.event_type, occurred_at=event.occurred_at,
                comment=event.comment,
            ) for event, name, actor in controls]
            rows.extend(DocumentControlActivityView(
                id=audit.id, category="permission", document_id=(audit.target_id if name else None),
                subject=name or kb.name, actor_name=actor, event_type=audit.action,
                occurred_at=audit.created_at,
            ) for audit, actor, name in audits)
            rows.extend(DocumentControlActivityView(
                id=run.id, category="index", document_id=run.document_id, subject=name,
                actor_name="索引服务", event_type=run.status, occurred_at=run.finished_at or run.started_at,
                comment=run.error_code,
            ) for run, name in runs)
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
            receipts = await session.execute(self._receipts(scope).where(
                DocumentControlReceipt.user_id == scope.user_id,
                KnowledgeDocument.is_current.is_(True),
            ).order_by(DocumentControlIssue.released_at.desc(), DocumentControlIssue.id))
            return DocumentControlInbox(
                reviews=[DocumentControlReviewTask(
                    document_id=doc.id, kb_id=doc.kb_id, name=doc.name, version_number=doc.version_number,
                    expected_current_id=expected_current_id,
                ) for doc, expected_current_id in reviews],
                receipts=[DocumentControlReceiptTask(
                    issue_id=issue.id, document_id=doc.id, kb_id=doc.kb_id, name=doc.name,
                    version_number=doc.version_number, acknowledged_at=receipt.acknowledged_at,
                ) for issue, doc, receipt, _ in receipts],
            )

    async def _controlled_library(
        self, session: AsyncSession, scope: ResourceScope, kb_id: UUID, *, lock: bool = False,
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
        self, session: AsyncSession, scope: ResourceScope, document_id: UUID, *,
        action: KnowledgeLibraryAction = "read",
    ) -> tuple[KnowledgeBase, KnowledgeDocument]:
        """按先库后文档顺序加锁，锁后复核身份、内容权限和原件状态。"""
        await require_membership(session, scope, write=True)
        original = await self.knowledge._document(session, scope, document_id)
        kb = await self._controlled_library(session, scope, original.kb_id, lock=True)
        active_actor = await session.scalar(
            self._active_members(scope, kb).where(User.id == scope.user_id)
            .with_for_update(read=True, of=(User, WorkspaceMembership))
        )
        if active_actor is None:
            raise ApplicationError("WORKSPACE_ACCESS_DENIED", "无权访问该工作空间", 403)
        await require_membership(session, scope, write=True)
        await self.knowledge.require_library_action(session, scope, kb, action)
        doc = await session.scalar(select(KnowledgeDocument).where(
            KnowledgeDocument.id == document_id, KnowledgeDocument.kb_id == kb.id, self._source_filter(scope),
        ).with_for_update().execution_options(populate_existing=True))
        if doc is None:
            raise ApplicationError("DOCUMENT_NOT_FOUND", "文档不存在", 404)
        if action == "contribute":
            await self.knowledge._require_document_read(session, scope, kb, doc)
        return kb, doc

    async def _validate_people(
        self, session: AsyncSession, scope: ResourceScope, kb: KnowledgeBase, doc: KnowledgeDocument, users: set[UUID],
        *, reviewers: bool = False,
    ) -> None:
        """确认指定成员在本空间仍有效，且已有该文件的读取权限。"""
        statement = self._active_members(scope, kb, reviewers=reviewers).where(User.id.in_(users)).order_by(User.id)
        # 防止送审或发行提交前，成员资格被并发撤销。
        available = set(await session.scalars(statement.with_for_update(read=True, of=(User, WorkspaceMembership))))
        if available != users:
            raise ApplicationError("DOCUMENT_CONTROL_MEMBERS_INVALID", "请选择当前受控库内的有效成员", 422)
        if doc.restricted:
            readers = set(await session.scalars(select(KnowledgeDocumentGrant.user_id).where(
                KnowledgeDocumentGrant.document_id == (doc.version_root_id or doc.id),
                KnowledgeDocumentGrant.workspace_id == scope.workspace_id,
                KnowledgeDocumentGrant.user_id.in_(users),
            )))
            if readers != users:
                raise ApplicationError("DOCUMENT_CONTROL_MEMBERS_INVALID", "指定成员缺少该文件的读取权限", 422)

    @staticmethod
    async def _current(session: AsyncSession, doc: KnowledgeDocument) -> KnowledgeDocument | None:
        """在库行锁内查找逻辑文档的当前生效版本。"""
        root = doc.version_root_id or doc.id
        current: KnowledgeDocument | None = await session.scalar(select(KnowledgeDocument).where(
            KnowledgeDocument.kb_id == doc.kb_id, KnowledgeDocument.workspace_id == doc.workspace_id,
            KnowledgeDocument.is_current.is_(True),
            or_(KnowledgeDocument.id == root, KnowledgeDocument.version_root_id == root),
        ))
        return current

    @staticmethod
    def _audit(
        session: AsyncSession, scope: ResourceScope, revision: DocumentControlRevision,
        event_type: DocumentControlEventType, occurred_at: datetime, *, issue_id: UUID | None = None,
    ) -> None:
        """将本次状态变更和当时的审批上下文追加到同一事务。"""
        session.add(DocumentControlEvent(
            document_id=revision.document_id, workspace_id=scope.workspace_id, actor_id=scope.user_id,
            event_type=event_type, occurred_at=occurred_at, reviewer_id=revision.reviewer_id,
            expected_current_id=revision.expected_current_id, candidate_sha256=revision.candidate_sha256,
            issue_id=issue_id,
            comment=revision.comment if event_type in ("approved", "returned") else None,
        ))

    @staticmethod
    def _require_candidate_snapshot(revision: DocumentControlRevision, doc: KnowledgeDocument) -> None:
        """原件指纹有变化时保留原审批状态，要求以新物理版本办理。"""
        if revision.candidate_sha256 != doc.sha256:
            raise ApplicationError(
                "DOCUMENT_CONTROL_SNAPSHOT_MISMATCH", "原件与送审时的版本不一致，请核对原件并上传新版本送审", 409,
            )

    async def submit(self, scope: ResourceScope, document_id: UUID, reviewer_id: UUID) -> None:
        """送审草稿或退回版本，保存候选指纹和提交时的现行版本标识。"""
        async with self.factory.begin() as session:
            kb, doc = await self._locked_document(session, scope, document_id, action="contribute")
            if doc.enforce_edit_baseline and doc.uploaded_by_user_id != scope.user_id:
                raise ApplicationError("DOCUMENT_CONTROL_OWNER_REQUIRED", "请由工作稿负责人送审", 403)
            if reviewer_id in {scope.user_id, doc.uploaded_by_user_id} or str(reviewer_id) in doc.editor_user_ids:
                raise ApplicationError("DOCUMENT_CONTROL_SELF_REVIEW", "本轮编制人或送审人不能担任审核人", 422)
            if doc.published_at is not None or doc.is_current:
                raise self._invalid_state()
            revision = await session.get(DocumentControlRevision, doc.id)
            if revision is not None:
                self._require_candidate_snapshot(revision, doc)
            if revision is not None and revision.status == "review":
                if revision.reviewer_id == reviewer_id:
                    await self._validate_people(session, scope, kb, doc, {reviewer_id}, reviewers=True)
                    return
                eligible = self._active_members(scope, kb, reviewers=True).where(
                    User.id == revision.reviewer_id, User.id != doc.uploaded_by_user_id,
                )
                editor_ids = [UUID(value) for value in doc.editor_user_ids]
                if editor_ids:
                    eligible = eligible.where(User.id.not_in(editor_ids))
                if doc.restricted:
                    eligible = eligible.where(select(KnowledgeDocumentGrant.user_id).where(
                        KnowledgeDocumentGrant.document_id == (doc.version_root_id or doc.id),
                        KnowledgeDocumentGrant.workspace_id == scope.workspace_id,
                        KnowledgeDocumentGrant.user_id == User.id,
                    ).exists())
                eligible_reviewer = await session.scalar(
                    eligible.with_for_update(read=True, of=(User, WorkspaceMembership)),
                )
                if eligible_reviewer is not None:
                    raise self._invalid_state()
            elif revision is not None and revision.status != "returned":
                raise self._invalid_state()
            if doc.status != "failed" and (doc.status != "ready" or doc.active_run_id is None):
                raise ApplicationError("DOCUMENT_VERSION_NOT_READY", "原件尚未保存，暂不能送审", 409)
            await self._validate_people(session, scope, kb, doc, {reviewer_id}, reviewers=True)
            current = await self._current(session, doc)
            current_id = current.id if current is not None else None
            if revision is not None and revision.status == "review" and current_id != revision.expected_current_id:
                raise self._baseline_conflict()
            if doc.enforce_edit_baseline and current_id != doc.edit_baseline_id:
                raise self._baseline_conflict()
            if current is not None and current.version_number >= doc.version_number:
                raise self._baseline_conflict()
            if revision is None:
                revision = DocumentControlRevision(
                    document_id=doc.id, workspace_id=scope.workspace_id, candidate_sha256=doc.sha256,
                )
                session.add(revision)
            revision.status = "review"
            revision.reviewer_id = reviewer_id
            revision.comment = ""
            revision.expected_current_id = current_id
            revision.submitted_at = datetime.now(UTC)
            revision.decided_at = None
            # 初次送审时先写版本，确保随后追加的审计事件有可引用的父行。
            await session.flush()
            self._audit(session, scope, revision, "submitted", revision.submitted_at)

    async def decide(self, scope: ResourceScope, document_id: UUID, decision: ReviewDecision, comment: str) -> None:
        """让当前获指派的有效审核人提交批准或退回结论。"""
        async with self.factory.begin() as session:
            _, doc = await self._locked_document(session, scope, document_id, action="review")
            revision = await session.get(DocumentControlRevision, doc.id)
            if (
                revision is None or revision.reviewer_id != scope.user_id or doc.uploaded_by_user_id == scope.user_id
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

    async def release(self, scope: ResourceScope, document_id: UUID, recipient_ids: list[UUID]) -> None:
        """原子切换现行版并写入发行与收件记录。"""
        recipients = set(recipient_ids)
        async with self.factory.begin() as session:
            kb, doc = await self._locked_document(session, scope, document_id, action="publish")
            revision = await session.get(DocumentControlRevision, doc.id)
            if revision is None:
                raise self._invalid_state()
            self._require_candidate_snapshot(revision, doc)
            if revision.status in ("released", "superseded"):
                issued_recipients = set(await session.scalars(select(DocumentControlReceipt.user_id)
                    .join(DocumentControlIssue).where(DocumentControlIssue.document_id == doc.id)))
                if issued_recipients == recipients:
                    return
                raise self._invalid_state()
            if revision.status != "approved" or doc.published_at is not None or doc.is_current:
                raise self._invalid_state()
            if doc.status != "failed" and (doc.status != "ready" or doc.active_run_id is None):
                raise ApplicationError("DOCUMENT_VERSION_NOT_READY", "原件尚未保存，暂不能发布", 409)
            if not recipients:
                raise ApplicationError("DOCUMENT_CONTROL_MEMBERS_INVALID", "请指定至少一位有效收件人", 422)
            await self._validate_people(session, scope, kb, doc, recipients)
            current = await self._current(session, doc)
            if (current.id if current is not None else None) != revision.expected_current_id:
                raise self._baseline_conflict()
            now = datetime.now(UTC)
            if current is not None:
                previous = await session.get(DocumentControlRevision, current.id)
                if (
                    current.version_number >= doc.version_number or current.published_at is None
                    or previous is None or previous.status != "released"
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
            issue_id = uuid4()
            session.add(DocumentControlIssue(
                id=issue_id, document_id=doc.id, workspace_id=scope.workspace_id, released_at=now,
            ))
            # 无 ORM 关系，先写发行确保签收行外键在插入时已存在。
            await session.flush()
            session.add_all(
                DocumentControlReceipt(issue_id=issue_id, user_id=user_id, workspace_id=scope.workspace_id)
                for user_id in recipients
            )
            self._audit(session, scope, revision, "released" if current is None else "replaced", now, issue_id=issue_id)

    async def acknowledge(self, scope: ResourceScope, issue_id: UUID) -> None:
        """仅签收本人的现行发行，重复签收保留首次时间。"""
        async with self.factory.begin() as session:
            await require_membership(session, scope, write=True)
            document_id = await session.scalar(select(DocumentControlIssue.document_id).join(DocumentControlReceipt)
                .where(
                    DocumentControlIssue.id == issue_id, DocumentControlIssue.workspace_id == scope.workspace_id,
                    DocumentControlReceipt.user_id == scope.user_id,
                ))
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
            if receipt.acknowledged_at is None:
                receipt.acknowledged_at = datetime.now(UTC)
                self._audit(session, scope, revision, "acknowledged", receipt.acknowledged_at, issue_id=issue_id)

    @staticmethod
    def _invalid_state() -> ApplicationError:
        """版本状态不支持此操作时保持原状态。"""
        return ApplicationError("DOCUMENT_CONTROL_STATE_CONFLICT", "当前文控状态不允许此操作", 409)

    @staticmethod
    def _baseline_conflict() -> ApplicationError:
        """拒绝基于已经被替换的版本签发。"""
        return ApplicationError("DOCUMENT_VERSION_CONFLICT", "当前版本已更新，请基于现行版重新提交", 409)
