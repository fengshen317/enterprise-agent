"""在线工作稿、保存确认、版本冻结和只读对比。"""

import asyncio
import hashlib
import logging
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from typing import Any
from uuid import UUID, uuid4

import httpx
from sqlalchemy import BigInteger, cast, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApplicationError
from app.models.identity import User, WorkspaceMembership
from app.models.knowledge import KnowledgeBase, KnowledgeDocument
from app.models.knowledge_editing import CheckpointKind, KnowledgeEditCheckpoint, KnowledgeEditDraft
from app.models.system import SystemMetadata
from app.schemas.auth import ResourceScope
from app.schemas.knowledge import KnowledgeVersionDiff
from app.schemas.knowledge_editing import (
    DraftFreezeInput,
    DraftInput,
    DraftList,
    DraftMember,
    DraftRebaseInput,
    DraftView,
    EditorCallback,
    EditorSession,
    OfficeComparison,
)
from app.services.auth import require_membership
from app.services.knowledge import KnowledgeService
from app.services.knowledge_objects import KnowledgeObjectError
from app.services.knowledge_office import KnowledgeOffice, OfficeAccessTicket, OfficeFileType, validate_office_file
from app.services.knowledge_version_diff import compare_originals

logger = logging.getLogger(__name__)
OFFICE_FINAL_SAVE_TIMEOUT = timedelta(minutes=2)
OFFICE_ERROR_STATUSES = {3, 7}
OFFICE_SWEEP_INTERVAL_SECONDS = 5
OFFICE_SWEEP_BATCH = 64
# 使用与发布接收器一致的双整数锁，避开任务调度器等单整数锁。
OFFICE_RELEASE_LOCK = (1330005571, 1)
OFFICE_RELEASE_HOLD_KEY = "knowledge_editor_release_hold"


class KnowledgeEditingService:
    """基于现有知识库权限、私有对象和版本入库流程。"""

    def __init__(self, knowledge: KnowledgeService) -> None:
        """使用知识库服务的会话、配置和存储。"""
        self.knowledge = knowledge
        self.factory = knowledge.factory
        self.office = KnowledgeOffice.configured(knowledge.settings)
        self.max_bytes = knowledge.settings.knowledge_max_file_bytes

    def _office_required(self) -> KnowledgeOffice:
        """仅在在线编辑相关接口要求文档服务配置。"""
        if self.office is None or self.knowledge.native is None:
            raise ApplicationError("KNOWLEDGE_EDITOR_UNAVAILABLE", "在线编辑服务尚未配置", 503)
        return self.office

    @staticmethod
    def _view(draft: KnowledgeEditDraft, eligible: list[DraftMember] | None = None) -> DraftView:
        """仅返回公开状态和已持久化的保存时间。"""
        return DraftView(
            id=draft.id, kb_id=draft.kb_id, folder_id=draft.folder_id,
            name=draft.name, status=draft.status, epoch=draft.epoch,
            source_document_id=draft.source_document_id, root_document_id=draft.root_document_id,
            base_document_id=draft.base_document_id, document_id=draft.document_id, saved_at=draft.saved_at,
            updated_at=draft.updated_at, owner_user_id=draft.owner_user_id, error=draft.error,
            collaborator_ids=[UUID(user_id) for user_id in draft.collaborator_ids], change_summary=draft.change_summary,
            eligible_collaborators=eligible or [],
        )

    @staticmethod
    def _not_found() -> ApplicationError:
        """统一处理无权读取和不存在的工作稿。"""
        return ApplicationError("KNOWLEDGE_DRAFT_NOT_FOUND", "在线工作稿不存在", 404)

    @staticmethod
    def _conflict() -> ApplicationError:
        """让过期标签页重新加载当前编辑期。"""
        return ApplicationError("KNOWLEDGE_DRAFT_CONFLICT", "工作稿状态已变化，请刷新后继续", 409)

    @staticmethod
    def _key(draft: KnowledgeEditDraft) -> str:
        """同一编辑期的协作者共享一个文档服务键。"""
        return f"ea-draft-{draft.id.hex}-{draft.epoch}"

    async def _control_library(
        self, session: AsyncSession, scope: ResourceScope, kb_id: UUID, *, lock: bool = False,
    ) -> KnowledgeBase:
        """确认原生受控库和资料员权限。"""
        await require_membership(session, scope, write=True)
        kb = await self.knowledge._kb(session, scope, kb_id, lock=lock)
        await self.knowledge.require_library_action(session, scope, kb, "contribute")
        if kb.control_kind is None or kb.backend != "native" or kb.status != "ready":
            raise ApplicationError("KNOWLEDGE_EDITOR_LIBRARY", "在线修订须在已就绪的受控库内进行", 409)
        return kb

    @staticmethod
    def _require_editing_enabled(kb: KnowledgeBase) -> None:
        """停用时阻止新写会话，保留在途存盘和既有草稿。"""
        if not kb.online_editing_enabled:
            raise ApplicationError("KNOWLEDGE_EDITOR_PAUSED", "本库未开放在线编辑，请联系库管理员", 409)

    async def _current(
        self, session: AsyncSession, kb: KnowledgeBase, root: UUID | None,
    ) -> KnowledgeDocument | None:
        """查询所在库中的现行版，供起草和权限复核使用。"""
        if root is None:
            return None
        document = await session.scalar(select(KnowledgeDocument).where(
            KnowledgeDocument.kb_id == kb.id,
            KnowledgeDocument.workspace_id == kb.workspace_id,
            KnowledgeDocument.is_current.is_(True),
            or_(KnowledgeDocument.id == root, KnowledgeDocument.version_root_id == root),
        ))
        return document

    async def _contributor(
        self, session: AsyncSession, draft: KnowledgeEditDraft, scope: ResourceScope, *, lock: bool = False,
    ) -> KnowledgeBase:
        """在每次打开、取件和回调时复核最新库权限和文件阅读范围。"""
        kb = await self._control_library(session, scope, draft.kb_id, lock=lock)
        if draft.source_document_id is not None:
            source = await self._current(session, kb, draft.root_document_id)
            if source is None:
                source = await self.knowledge._document(session, scope, draft.source_document_id)
            await self.knowledge._require_document_read(session, scope, kb, source)
        return kb

    async def _load(
        self, session: AsyncSession, scope: ResourceScope, draft_id: UUID, *, owner: bool = False, lock: bool = False,
        require_editing_enabled: bool = False,
    ) -> KnowledgeEditDraft:
        """按空间、工作稿成员及当前资源权限读取。"""
        query = select(KnowledgeEditDraft).where(
            KnowledgeEditDraft.id == draft_id, KnowledgeEditDraft.workspace_id == scope.workspace_id,
        )
        draft = await session.scalar(query.with_for_update() if lock else query)
        if draft is None or (
            draft.owner_user_id != scope.user_id and (owner or str(scope.user_id) not in draft.collaborator_ids)
        ):
            raise self._not_found()
        kb = await self._contributor(session, draft, scope, lock=require_editing_enabled)
        if require_editing_enabled:
            self._require_editing_enabled(kb)
        return draft

    async def _write_checkpoint(
        self, session: AsyncSession, draft: KnowledgeEditDraft, content: bytes, kind: CheckpointKind,
    ) -> None:
        """先校验 MinIO 对象完整性，再为工作稿更新确认指针。"""
        file_type = OfficeFileType.detect(draft.name) or OfficeFileType.DOCX
        validate_office_file(content, self.max_bytes, file_type)
        digest = hashlib.sha256(content).hexdigest()
        key = f"ws/{draft.workspace_id}/editing/{draft.id}/{digest}.{file_type}"
        objects = self.knowledge._native_service().objects
        try:
            await objects.put(key, content, file_type.mime, digest)
            stored = await objects.head(key)
        except KnowledgeObjectError as exc:
            raise ApplicationError("KNOWLEDGE_EDITOR_STORAGE", "保存在线工作稿失败，可重试", 502) from exc
        if stored.sha256 != digest or stored.content_length != len(content):
            raise ApplicationError("KNOWLEDGE_EDITOR_STORAGE", "在线工作稿存储校验失败", 502)
        if kind == "initial":
            # 读取去重记录会触发自动 flush，先补齐新工作稿的必填字段。
            draft.checkpoint_key, draft.checkpoint_sha256 = key, digest
        previous = await session.scalar(select(KnowledgeEditCheckpoint.id).where(
            KnowledgeEditCheckpoint.draft_id == draft.id, KnowledgeEditCheckpoint.epoch == draft.epoch,
            KnowledgeEditCheckpoint.sha256 == digest, KnowledgeEditCheckpoint.kind == kind,
        ))
        if previous is not None and kind == "intermediate":
            return
        now = datetime.now(UTC)
        draft.checkpoint_key, draft.checkpoint_sha256 = key, digest
        draft.saved_at = draft.updated_at = now
        if previous is None:
            session.add(KnowledgeEditCheckpoint(
                draft_id=draft.id, epoch=draft.epoch, sha256=digest, object_key=key, kind=kind, saved_at=now,
            ))

    async def _read_object(self, key: str | None, expected_hash: str | None = None) -> bytes:
        """读取已授权的私有原件，冻结前再次校验内容。"""
        if not key:
            raise ApplicationError("DOCUMENT_NOT_FOUND", "文档原件不存在", 404)
        try:
            content = await self.knowledge._native_service().objects.read(key, max_bytes=self.max_bytes)
        except KnowledgeObjectError as exc:
            raise ApplicationError("KNOWLEDGE_EDITOR_STORAGE", "读取文档原件失败，可重试", 502) from exc
        if expected_hash is not None and hashlib.sha256(content).hexdigest() != expected_hash:
            raise ApplicationError("KNOWLEDGE_EDITOR_STORAGE", "文档原件校验失败", 502)
        return content

    async def create(
        self, scope: ResourceScope, kb_id: UUID, body: DraftInput, *, upload: bytes | None = None,
    ) -> DraftView:
        """用已授权原件、上传 Office 文件或空白模板创建工作稿。"""
        self._office_required()
        async with self.factory.begin() as session:
            kb = await self._control_library(session, scope, kb_id, lock=True)
            self._require_editing_enabled(kb)
            source_id = body.source_document_id
            folder_id = body.folder_id
            root: UUID | None = None
            current: KnowledgeDocument | None = None
            name = (body.name or "").strip()
            file_type = OfficeFileType.detect(PurePosixPath(name.replace("\\", "/")).name)
            if source_id is not None:
                if upload is not None:
                    raise ApplicationError("KNOWLEDGE_EDITOR_SOURCE", "请只选择一种工作稿来源", 422)
                source = await self.knowledge._document(session, scope, source_id)
                if source.kb_id != kb.id:
                    raise self._not_found()
                await self.knowledge._require_document_read(session, scope, kb, source)
                if folder_id is not None and folder_id != source.folder_id:
                    raise ApplicationError("KNOWLEDGE_FOLDER_CONFLICT", "修订版须沿用原文件目录", 422)
                folder_id = source.folder_id
                source_type = OfficeFileType.detect(source.name)
                if source_type is None:
                    raise ApplicationError("KNOWLEDGE_EDITOR_FORMAT", "当前支持在线编辑 DOCX 和 XLSX", 422)
                if file_type is not None and file_type != source_type:
                    raise ApplicationError("KNOWLEDGE_EDITOR_FORMAT", "工作稿格式必须与来源文件一致", 422)
                file_type = source_type
                root = source.version_root_id or source.id
                existing = await session.scalar(select(KnowledgeEditDraft).where(
                    KnowledgeEditDraft.kb_id == kb.id, KnowledgeEditDraft.root_document_id == root,
                    KnowledgeEditDraft.status != "frozen",
                ))
                if existing is not None:
                    if existing.owner_user_id != scope.user_id and str(scope.user_id) not in existing.collaborator_ids:
                        raise ApplicationError("KNOWLEDGE_DRAFT_OCCUPIED", "该文件已有进行中的修订，请联系资料员", 409)
                    return self._view(existing)
                current = await self._current(session, kb, root)
                content = await self._read_object(source.object_key, source.sha256)
                name = name or source.name
            else:
                if folder_id is not None:
                    await self.knowledge._folder(session, kb, folder_id)
                file_type = file_type or OfficeFileType.DOCX
                content = file_type.blank() if upload is None else upload
            filename = PurePosixPath(name.replace("\\", "/")).name
            if not filename or filename in {".", ".."}:
                raise ApplicationError("KNOWLEDGE_DRAFT_NAME", "请输入在线文档名称", 422)
            suffix = f".{file_type}"
            stem = filename[:-len(suffix)] if filename.lower().endswith(suffix) else filename
            filename = f"{stem[:250 - len(suffix)]}{suffix}"
            now = datetime.now(UTC)
            draft = KnowledgeEditDraft(
                id=uuid4(), workspace_id=scope.workspace_id, kb_id=kb.id, folder_id=folder_id,
                owner_user_id=scope.user_id,
                base_document_id=current.id if current is not None else None, source_document_id=source_id,
                root_document_id=root, name=filename,
                status="editing", epoch=1, collaborator_ids=[], participant_ids=[], epoch_participant_ids=[],
                change_summary=body.change_summary.strip(), error="", saved_at=now, updated_at=now,
            )
            session.add(draft)
            await self._write_checkpoint(session, draft, content, "initial")
            return self._view(draft)

    async def list_drafts(self, scope: ResourceScope, kb_id: UUID) -> DraftList:
        """列出当前资料员可访问的活动工作稿。"""
        items: list[DraftView] = []
        async with self.factory() as session:
            kb = await self._control_library(session, scope, kb_id)
            available = kb.online_editing_enabled and self.office is not None and self.knowledge.native is not None
            rows = await session.scalars(select(KnowledgeEditDraft).where(
                KnowledgeEditDraft.kb_id == kb_id, KnowledgeEditDraft.workspace_id == scope.workspace_id,
                KnowledgeEditDraft.status != "frozen",
                or_(
                    KnowledgeEditDraft.owner_user_id == scope.user_id,
                    KnowledgeEditDraft.collaborator_ids.contains([str(scope.user_id)]),
                ),
            ).order_by(KnowledgeEditDraft.updated_at.desc()))
            for draft in rows:
                try:
                    await self._contributor(session, draft, scope)
                except ApplicationError:
                    continue
                items.append(self._view(draft))
        return DraftList(items=items, editor_available=available)

    async def _eligible(
        self, session: AsyncSession, draft: KnowledgeEditDraft,
    ) -> list[DraftMember]:
        """交给创建人选择仍满足该稿权限的成员。"""
        entries = await session.execute(select(User.id, User.display_name).join(
            WorkspaceMembership, WorkspaceMembership.user_id == User.id,
        ).where(
            WorkspaceMembership.workspace_id == draft.workspace_id,
            WorkspaceMembership.status == "active", User.id != draft.owner_user_id,
        ).order_by(User.display_name, User.id))
        visible: list[DraftMember] = []
        for user_id, name in entries:
            try:
                await self._contributor(session, draft, ResourceScope(user_id=user_id, workspace_id=draft.workspace_id))
            except ApplicationError:
                continue
            visible.append(DraftMember(user_id=user_id, display_name=name))
        return visible

    async def status(self, scope: ResourceScope, draft_id: UUID) -> DraftView:
        """返回最新状态，并恢复等待入库的最终保存操作。"""
        await self._check_epoch_access(scope, draft_id)
        async with self.factory.begin() as session:
            draft = await self._load(session, scope, draft_id, lock=True)
            self._expire_final_save(draft)
            ready = draft.status == "finalizing" and not draft.office_open
        if ready:
            await self._materialize(draft_id)
        async with self.factory() as session:
            draft = await self._load(session, scope, draft_id)
            eligible = await self._eligible(session, draft) if draft.owner_user_id == scope.user_id else None
            return self._view(draft, eligible)

    async def collaborators(self, scope: ResourceScope, draft_id: UUID, members: list[UUID]) -> DraftView:
        """覆盖协作名单，撤销活跃协作时结束原编辑期。"""
        drop: tuple[str, list[str]] | None = None
        async with self.factory.begin() as session:
            draft = await self._load(session, scope, draft_id, owner=True, lock=True)
            if draft.status != "editing":
                raise self._conflict()
            desired = set(members)
            for user_id in desired:
                if user_id == scope.user_id:
                    continue
                await self._contributor(session, draft, ResourceScope(user_id=user_id, workspace_id=scope.workspace_id))
            desired.discard(scope.user_id)
            allowed = {str(user_id) for user_id in desired} | {str(scope.user_id)}
            if draft.office_open and not set(draft.epoch_participant_ids) <= allowed:
                drop = self._close_unconfirmed(draft)
            draft.collaborator_ids = sorted(str(user_id) for user_id in desired)
            draft.updated_at = datetime.now(UTC)
            result = self._view(draft, await self._eligible(session, draft))
        if drop is not None:
            await self._disconnect(*drop)
        return result

    async def _disconnect(self, key: str, users: list[str]) -> None:
        """使远端旧会话退出，平台代次先行失效以封闭迟到写入。"""
        try:
            await self._office_required().disconnect(key, users)
        except (ApplicationError, httpx.HTTPError, ValueError):
            logger.warning("断开在线文档旧编辑期失败")

    def _close_unconfirmed(self, draft: KnowledgeEditDraft) -> tuple[str, list[str]]:
        """撤权后保留已确认检查点并阻止原编辑期继续提交。"""
        drop = (self._key(draft), draft.epoch_participant_ids)
        draft.epoch += 1
        draft.office_open = False
        draft.epoch_participant_ids = []
        draft.status = "failed"
        draft.error = "协作成员权限发生变化，请重新打开工作稿核对最后保存内容"
        draft.updated_at = datetime.now(UTC)
        return drop

    async def _all_participants_authorized(self, session: AsyncSession, draft: KnowledgeEditDraft) -> bool:
        """复核本次编辑期内全部写入会话的资格。"""
        for user_id in draft.epoch_participant_ids:
            try:
                await self._contributor(session, draft, ResourceScope(
                    user_id=UUID(user_id), workspace_id=draft.workspace_id,
                ))
            except ApplicationError:
                return False
        return True

    async def _check_epoch_access(self, scope: ResourceScope, draft_id: UUID) -> None:
        """协作者轮询时及时撤掉不再合法的编辑期。"""
        drop: tuple[str, list[str]] | None = None
        async with self.factory.begin() as session:
            draft = await session.scalar(select(KnowledgeEditDraft).where(
                KnowledgeEditDraft.id == draft_id, KnowledgeEditDraft.workspace_id == scope.workspace_id,
            ).with_for_update())
            if draft and scope.user_id != draft.owner_user_id and str(scope.user_id) not in draft.collaborator_ids:
                raise self._not_found()
            if draft and draft.office_open and not await self._all_participants_authorized(session, draft):
                drop = self._close_unconfirmed(draft)
        if drop is not None:
            await self._disconnect(*drop)

    async def maintain_forever(self) -> None:
        """周期性关闭已撤权的编辑期并恢复等待入库的最终保存。"""
        while True:
            try:
                await self._maintain_active_drafts()
            except (ApplicationError, SQLAlchemyError):
                logger.warning("在线工作稿定期复核失败，将于下一周期重试")
            await asyncio.sleep(OFFICE_SWEEP_INTERVAL_SECONDS)

    async def _maintain_active_drafts(self) -> None:
        """分页浏览活动工作稿，跳过已被回调占用的记录。"""
        cursor: UUID | None = None
        while True:
            query = select(KnowledgeEditDraft.id).where(
                KnowledgeEditDraft.status.in_(("editing", "finalizing")),
                or_(KnowledgeEditDraft.office_open.is_(True), KnowledgeEditDraft.status == "finalizing"),
            ).order_by(KnowledgeEditDraft.id).limit(OFFICE_SWEEP_BATCH)
            if cursor is not None:
                query = query.where(KnowledgeEditDraft.id > cursor)
            async with self.factory() as session:
                ids = list(await session.scalars(query))
            if not ids:
                return
            for draft_id in ids:
                await self._maintain_draft(draft_id)
            cursor = ids[-1]

    async def _maintain_draft(self, draft_id: UUID) -> None:
        """对单个工作稿复核会话资格和异步保存进度。"""
        drop: tuple[str, list[str]] | None = None
        ready = False
        async with self.factory.begin() as session:
            draft = await session.scalar(select(KnowledgeEditDraft).where(
                KnowledgeEditDraft.id == draft_id,
                KnowledgeEditDraft.status.in_(("editing", "finalizing")),
            ).with_for_update(skip_locked=True))
            if draft is None:
                return
            if draft.office_open and not await self._all_participants_authorized(session, draft):
                drop = self._close_unconfirmed(draft)
            else:
                self._expire_final_save(draft)
                ready = draft.status == "finalizing" and not draft.office_open
        if drop is not None:
            await self._disconnect(*drop)
        if ready:
            await self._materialize(draft_id)

    @staticmethod
    def _expire_final_save(draft: KnowledgeEditDraft) -> None:
        """未获最终保存时保留工作稿供编辑者恢复。"""
        if (
            draft.status == "finalizing" and draft.office_open and draft.freeze_requested_at is not None
            and datetime.now(UTC) - draft.freeze_requested_at > OFFICE_FINAL_SAVE_TIMEOUT
        ):
            draft.status = "failed"
            draft.error = "未收到最终保存，请恢复工作稿并核对最后保存内容"
            draft.updated_at = datetime.now(UTC)

    async def session(self, scope: ResourceScope, draft_id: UUID) -> EditorSession:
        """签发当前工作稿的会话配置，并记录可能修改内容的成员。"""
        office = self._office_required()
        await self._check_epoch_access(scope, draft_id)
        async with self.factory.begin() as session:
            draft = await self._load(session, scope, draft_id, lock=True, require_editing_enabled=True)
            if draft.status != "editing":
                raise self._conflict()
            session_allowed = await session.scalar(select(func.pg_try_advisory_xact_lock_shared(*OFFICE_RELEASE_LOCK)))
            if not session_allowed or await session.scalar(select(SystemMetadata.key).where(
                SystemMetadata.key == OFFICE_RELEASE_HOLD_KEY,
                cast(SystemMetadata.value, BigInteger) > func.extract("epoch", func.clock_timestamp()),
            )) is not None:
                raise ApplicationError("KNOWLEDGE_EDITOR_MAINTENANCE", "系统正在更新，请稍后再打开在线编辑", 503)
            user = await session.get(User, scope.user_id)
            if user is None:
                raise self._not_found()
            member = str(scope.user_id)
            if not draft.office_open:
                await self._record_epoch_start(session, draft)
            draft.office_open = True
            draft.participant_ids = sorted(set(draft.participant_ids) | {member})
            draft.epoch_participant_ids = sorted(set(draft.epoch_participant_ids) | {member})
            file_type = OfficeFileType.detect(draft.name) or OfficeFileType.DOCX
            config: dict[str, Any] = {
                "documentType": file_type.editor_type,
                "document": {
                    "fileType": file_type.value, "key": self._key(draft), "title": draft.name,
                    "url": office.signed_source(scope, draft.id, "draft", draft.epoch),
                    "permissions": {"edit": True, "download": False, "print": False},
                },
                "editorConfig": {
                    "mode": "edit", "lang": "zh",
                    "callbackUrl": f"{office.platform_url}/api/knowledge-office/callback/{draft.id}/{draft.epoch}",
                    "user": {"id": member, "name": user.display_name},
                    "coEditing": {"mode": "fast", "change": False},
                    "customization": {"autosave": True, "forcesave": True},
                },
            }
            config["token"] = office.sign(config, short_lived=True)
            return EditorSession(editor_url=office.browser_url, config=config, epoch=draft.epoch)

    async def _record_epoch_start(self, session: AsyncSession, draft: KnowledgeEditDraft) -> None:
        """保存本轮公用的起始原件，以处理无改动关闭。"""
        initial = await session.scalar(select(KnowledgeEditCheckpoint.id).where(
            KnowledgeEditCheckpoint.draft_id == draft.id, KnowledgeEditCheckpoint.epoch == draft.epoch,
            KnowledgeEditCheckpoint.kind == "initial",
        ))
        if initial is None:
            session.add(KnowledgeEditCheckpoint(
                draft_id=draft.id, epoch=draft.epoch, kind="initial", object_key=draft.checkpoint_key,
                sha256=draft.checkpoint_sha256, saved_at=draft.saved_at,
            ))

    async def content(self, ticket: OfficeAccessTicket) -> tuple[bytes, str]:
        """票据和当前权限均有效时，返回原件及其媒体类型。"""
        key: str | None
        file_type = OfficeFileType.DOCX
        async with self.factory() as session:
            if ticket.kind == "draft":
                draft = await self._load(session, ticket.scope, ticket.target)
                if draft.epoch != ticket.epoch or draft.status != "editing":
                    raise self._conflict()
                key, digest = draft.checkpoint_key, draft.checkpoint_sha256
                file_type = OfficeFileType.detect(draft.name) or file_type
            elif ticket.kind == "checkpoint":
                draft = await self._load(session, ticket.scope, ticket.target)
                checkpoint = await session.scalar(select(KnowledgeEditCheckpoint).where(
                    KnowledgeEditCheckpoint.draft_id == draft.id,
                    KnowledgeEditCheckpoint.sha256 == ticket.checkpoint,
                ).limit(1))
                if checkpoint is None:
                    raise self._not_found()
                key, digest = checkpoint.object_key, checkpoint.sha256
            elif ticket.kind == "version":
                doc = await self._readable_docx(session, ticket.scope, ticket.target)
                key, digest = doc.object_key, doc.sha256
            else:
                raise self._not_found()
        return await self._read_object(key, digest), file_type.mime

    async def freeze(self, scope: ResourceScope, draft_id: UUID, body: DraftFreezeInput) -> DraftView:
        """关闭新写会话，并等待编辑期最终保存后创建候选版本。"""
        async with self.factory.begin() as session:
            draft = await self._load(session, scope, draft_id, owner=True, lock=True)
            if draft.status in {"frozen", "finalizing"}:
                return self._view(draft)
            if draft.status != "editing" or draft.epoch != body.epoch:
                raise self._conflict()
            draft.status = "finalizing"
            draft.updated_at = draft.freeze_requested_at = datetime.now(UTC)
            if body.change_summary is not None:
                draft.change_summary = body.change_summary.strip()
            ready = not draft.office_open
            view = self._view(draft)
        if ready:
            await self._materialize(draft_id)
            return await self.status(scope, draft_id)
        return view

    async def recover(self, scope: ResourceScope, draft_id: UUID, epoch: int) -> DraftView:
        """重新开始编辑已确认的检查点，原会话再到达的回调一律失效。"""
        async with self.factory.begin() as session:
            draft = await self._load(session, scope, draft_id, owner=True, lock=True)
            if draft.status != "failed" or draft.epoch != epoch:
                raise self._conflict()
            drop = (self._key(draft), draft.epoch_participant_ids)
            draft.epoch += 1
            draft.office_open = False
            draft.epoch_participant_ids = []
            draft.freeze_requested_at = None
            draft.status = "editing"
            draft.error = ""
            draft.updated_at = datetime.now(UTC)
            result = self._view(draft)
        await self._disconnect(*drop)
        return result

    async def rebase(self, scope: ResourceScope, draft_id: UUID, body: DraftRebaseInput) -> DraftView:
        """由负责人明确确认新的现行基线，并保留已确认的工作稿。"""
        async with self.factory.begin() as session:
            draft = await self._load(session, scope, draft_id, owner=True, lock=True)
            if draft.status not in {"editing", "failed"} or draft.epoch != body.epoch or draft.office_open:
                raise self._conflict()
            kb = await self._control_library(session, scope, draft.kb_id, lock=True)
            current = await self._current(session, kb, draft.root_document_id)
            if current is None or current.id != body.base_document_id:
                raise self._conflict()
            await self.knowledge._require_document_read(session, scope, kb, current)
            draft.base_document_id = current.id
            draft.status = "editing"
            draft.freeze_requested_at = None
            draft.error = ""
            draft.updated_at = datetime.now(UTC)
            return self._view(draft)

    async def callback(self, draft_id: UUID, epoch: int, event: EditorCallback) -> None:
        """只在成功持久化后向编辑服务确认最后一次保存。"""
        office = self._office_required()
        drop: tuple[str, list[str]] | None = None
        ready = False
        async with self.factory.begin() as session:
            draft = await session.scalar(select(KnowledgeEditDraft).where(
                KnowledgeEditDraft.id == draft_id,
            ).with_for_update())
            if event.key != f"ea-draft-{draft_id.hex}-{epoch}":
                return
            # 权限改变后任何迟到内容都不能覆盖已确认的工作稿。
            if draft is None or draft.epoch != epoch or not draft.office_open:
                if event.status == 1 and event.users:
                    drop = event.key, event.users
            elif not await self._all_participants_authorized(session, draft):
                drop = self._close_unconfirmed(draft)
            elif draft.status in {"editing", "finalizing"}:
                ready = await self._save_callback(session, office, draft, event)
        if drop:
            await self._disconnect(*drop)
        if ready:
            await self._materialize(draft_id)

    async def _save_callback(
        self, session: AsyncSession, office: KnowledgeOffice, draft: KnowledgeEditDraft, event: EditorCallback,
    ) -> bool:
        """区分最终保存、无更改关闭、检查点和保存错误。"""
        if event.status in OFFICE_ERROR_STATUSES:
            draft.status = "failed"
            draft.error = "编辑服务保存失败，请恢复工作稿并核对内容"
            draft.updated_at = datetime.now(UTC)
            return False
        if event.status in {2, 6}:
            if not event.url:
                raise ApplicationError("KNOWLEDGE_EDITOR_SOURCE", "编辑服务未提供保存文件", 502)
            content = await office.download(event.url, self.max_bytes)
            await self._write_checkpoint(session, draft, content, "final" if event.status == 2 else "intermediate")
        if event.status == 4:
            initial = await session.scalar(select(KnowledgeEditCheckpoint).where(
                KnowledgeEditCheckpoint.draft_id == draft.id, KnowledgeEditCheckpoint.epoch == draft.epoch,
                KnowledgeEditCheckpoint.kind == "initial",
            ))
            if initial is None:
                draft.status = "failed"
                draft.error = "编辑服务未返回可确认的最终原件，请恢复后核对内容"
                draft.updated_at = datetime.now(UTC)
                return False
            draft.checkpoint_key, draft.checkpoint_sha256 = initial.object_key, initial.sha256
            draft.saved_at = initial.saved_at
        if event.status not in {2, 4}:
            return False
        draft.office_open = False
        draft.epoch_participant_ids = []
        draft.updated_at = datetime.now(UTC)
        if draft.status == "editing":
            draft.epoch += 1
        return draft.status == "finalizing"

    async def _materialize(self, draft_id: UUID) -> None:
        """用固定的草稿 ID 幂等入库并校验起草基线。"""
        async with self.factory() as session:
            draft = await session.get(KnowledgeEditDraft, draft_id)
            if draft is None or draft.status != "finalizing" or draft.office_open:
                return
        scope = ResourceScope(user_id=draft.owner_user_id, workspace_id=draft.workspace_id)
        try:
            content = await self._read_object(draft.checkpoint_key, draft.checkpoint_sha256)
            file_type = OfficeFileType.detect(draft.name) or OfficeFileType.DOCX
            version = await self.knowledge.upload(
                scope, draft.kb_id, draft.name, content, file_type.mime,
                version_of=draft.base_document_id or draft.source_document_id,
                change_summary=draft.change_summary, idempotency_key=str(draft.id),
                enforce_expected_current=True, expected_current_id=draft.base_document_id,
                editor_user_ids=tuple(UUID(user_id) for user_id in draft.participant_ids),
                folder_id=draft.folder_id,
            )
        except ApplicationError as exc:
            async with self.factory.begin() as session:
                pending = await session.get(KnowledgeEditDraft, draft_id, with_for_update=True)
                if pending is not None and pending.epoch == draft.epoch and pending.status == "finalizing":
                    if exc.status_code < 500:
                        pending.status = "failed"
                    pending.error = exc.message
                    pending.updated_at = datetime.now(UTC)
            return
        async with self.factory.begin() as session:
            pending = await session.get(KnowledgeEditDraft, draft_id, with_for_update=True)
            if pending is not None and pending.epoch == draft.epoch and pending.status == "finalizing":
                pending.document_id = version.id
                pending.root_document_id = version.version_root_id or version.id
                pending.status = "frozen"
                pending.error = ""
                pending.updated_at = datetime.now(UTC)

    async def _readable_docx(
        self, session: AsyncSession, scope: ResourceScope, document_id: UUID,
    ) -> KnowledgeDocument:
        """只给 Word 原件启用编辑器红线。"""
        doc = await self._readable_version(session, scope, document_id)
        if OfficeFileType.detect(doc.name) != OfficeFileType.DOCX or not doc.object_key:
            raise ApplicationError("KNOWLEDGE_EDITOR_DOCX", "该版本不能用 DOCX 原件对比", 422)
        return doc

    async def _readable_version(
        self, session: AsyncSession, scope: ResourceScope, document_id: UUID,
    ) -> KnowledgeDocument:
        """使用现有文档原件授权检查比较基线。"""
        doc = await self.knowledge._document(session, scope, document_id)
        kb = await self.knowledge._kb(session, scope, doc.kb_id)
        await self.knowledge._require_document_read(session, scope, kb, doc)
        return doc

    async def draft_version_diff(
        self, scope: ResourceScope, draft_id: UUID, against: UUID,
    ) -> KnowledgeVersionDiff:
        """比较工作稿最后一次确认保存的内容与同一版本链的基线。"""
        async with self.factory() as session:
            draft = await self._load(session, scope, draft_id)
            before = await self._readable_version(session, scope, against)
            if before.kb_id != draft.kb_id or (before.version_root_id or before.id) != draft.root_document_id:
                raise self._not_found()
        before_content = await self._read_object(before.object_key, before.sha256)
        saved_content = await self._read_object(draft.checkpoint_key, draft.checkpoint_sha256)
        return await asyncio.to_thread(compare_originals, before.name, before_content, draft.name, saved_content)

    async def comparison(self, scope: ResourceScope, document_id: UUID, against: UUID) -> OfficeComparison:
        """分别校验同一版本链的两份 DOCX，并初始化只读红线对比。"""
        office = self._office_required()
        async with self.factory() as session:
            before = await self._readable_docx(session, scope, against)
            after = await self._readable_docx(session, scope, document_id)
            if before.kb_id != after.kb_id or (before.version_root_id or before.id) != (
                after.version_root_id or after.id
            ):
                raise ApplicationError("DOCUMENT_NOT_FOUND", "文档版本不存在", 404)
            key = f"ea-view-{before.id.hex}-{after.id.hex}-{scope.user_id.hex}"
            return await self._comparison_config(
                session, office, scope, before, key, office.signed_source(scope, after.id, "version"),
            )

    async def draft_comparison(
        self, scope: ResourceScope, draft_id: UUID, against: UUID | None,
    ) -> OfficeComparison:
        """将最后落盘的工作稿检查点和获准读取的基线原件作只读比较。"""
        office = self._office_required()
        async with self.factory() as session:
            draft = await self._load(session, scope, draft_id)
            if OfficeFileType.detect(draft.name) != OfficeFileType.DOCX:
                raise ApplicationError("KNOWLEDGE_EDITOR_FORMAT", "请在待处理版本中查看 Excel 单元格差异", 422)
            target = against or draft.base_document_id
            if target is None:
                raise ApplicationError("DOCUMENT_NOT_FOUND", "首次起草的文件没有可比较的基线", 404)
            before = await self._readable_docx(session, scope, target)
            if before.kb_id != draft.kb_id or (before.version_root_id or before.id) != draft.root_document_id:
                raise ApplicationError("DOCUMENT_NOT_FOUND", "文档版本不存在", 404)
            key = "ea-checkpoint-" + hashlib.sha256(
                f"{before.id}:{draft.id}:{draft.checkpoint_sha256}:{scope.user_id}".encode()
            ).hexdigest()
            after_url = office.signed_source(scope, draft.id, "checkpoint", checkpoint=draft.checkpoint_sha256)
            result = await self._comparison_config(session, office, scope, before, key, after_url)
            result.saved_at = draft.saved_at
            return result

    @staticmethod
    async def _comparison_config(
        session: AsyncSession, office: KnowledgeOffice, scope: ResourceScope,
        before: KnowledgeDocument, key: str, after_url: str,
    ) -> OfficeComparison:
        """以当前实名会话签发只读配置，避免匿名协作提示截断比较。"""
        user = await session.get(User, scope.user_id)
        editor_user = {"id": str(scope.user_id), "name": user.display_name if user else "文控成员"}
        config: dict[str, Any] = {
            "documentType": "word",
            "document": {
                "fileType": "docx", "key": key, "title": before.name,
                "url": office.signed_source(scope, before.id, "version"),
                "permissions": {"edit": False, "download": False, "print": False},
            },
            "editorConfig": {"mode": "view", "lang": "zh", "user": editor_user},
        }
        change: dict[str, Any] = {"c": "compare", "fileType": "docx", "url": after_url}
        config["token"] = office.sign(config, short_lived=True)
        change["token"] = office.sign(change, short_lived=True)
        return OfficeComparison(editor_url=office.browser_url, config=config, comparison=change)
