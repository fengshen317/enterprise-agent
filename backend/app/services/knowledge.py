"""知识库权限、文档状态与 RAGFlow 调用编排。"""

import asyncio
import base64
import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import zip_longest
from uuid import UUID

from sqlalchemy import and_, delete, func, or_, select, true, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.elements import ColumnElement

from app.cli.knowledge_preview_converter import MAX_PREVIEW_BYTES
from app.core.config import Settings
from app.core.errors import ApplicationError
from app.models.document_control import (
    DocumentControlApprovalRun,
    DocumentControlApprovalTask,
    DocumentControlRevision,
)
from app.models.identity import User, WorkspaceMembership
from app.models.knowledge import (
    KnowledgeBase,
    KnowledgeDocument,
    KnowledgeDocumentGrant,
    KnowledgeDocumentOperation,
    KnowledgeFolder,
    KnowledgeIndexedChunk,
    KnowledgeIndexRun,
    KnowledgeMemberGroup,
    KnowledgePermissionAudit,
    KnowledgeVectorRebuildItem,
    KnowledgeVectorRebuildJob,
)
from app.models.knowledge_editing import KnowledgeEditDraft
from app.schemas.auth import ResourceScope
from app.schemas.knowledge import (
    MAX_RESTRICTED_DOCUMENTS,
    DocumentOperationView,
    DocumentParseInput,
    DocumentReaders,
    KnowledgeAccessMember,
    KnowledgeBaseInput,
    KnowledgeBaseView,
    KnowledgeChunk,
    KnowledgeChunkItem,
    KnowledgeChunkPage,
    KnowledgeDocumentBatchFolder,
    KnowledgeDocumentPage,
    KnowledgeDocumentVersionView,
    KnowledgeDocumentView,
    KnowledgeFolderInput,
    KnowledgeFolderView,
    KnowledgeLibraryAction,
    KnowledgeLibraryPermissions,
    KnowledgeLibraryPermissionsView,
    KnowledgePermissionGroupInput,
    KnowledgePermissionGroupView,
    KnowledgePermissionSubjects,
    KnowledgeRetrievalSettings,
    KnowledgeSearchArgs,
    KnowledgeSearchResult,
    KnowledgeVectorRebuildItemView,
    KnowledgeVectorRebuildRequest,
    KnowledgeVectorRebuildView,
    KnowledgeVersionDiff,
    KnowledgeVisualProfileChoice,
    KnowledgeVisualProfileChoices,
    NativeParseSettings,
    ParserSettings,
    RetrievalTestChunk,
    RetrievalTestInput,
    RetrievalTestResult,
)
from app.services.auth import require_membership
from app.services.config_service import ConfigService
from app.services.document_operations import DocumentWrite
from app.services.image_understanding import ImagePolicy
from app.services.knowledge_evidence import select_complementary
from app.services.knowledge_figures import retrieval_positions
from app.services.knowledge_migration import (
    READ_ONLY_MIGRATION_PHASES,
    REPLAY_LEGACY_PHASE,
    ReplayTarget,
    complete_native_upload,
    document_snapshot,
    record_change,
)
from app.services.knowledge_native import NativeKnowledge
from app.services.knowledge_objects import (
    KnowledgeObjectError,
    KnowledgeObjectNotFound,
    KnowledgeObjectRangeError,
    KnowledgeObjectRead,
)
from app.services.knowledge_parsing import native_chunk_strategy
from app.services.knowledge_permissions import (
    library_actions,
    library_visible,
    permission_subjects,
    permission_view,
    store_group,
    store_library_permissions,
)
from app.services.knowledge_previews import rendered_pdf_page_count
from app.services.knowledge_reranker import MAX_CROSS_ENCODER_CANDIDATES, is_cross_encoder, rerank_chunks
from app.services.knowledge_strategy import ChunkOptions
from app.services.knowledge_text import reading_override
from app.services.knowledge_version_diff import compare_document_versions
from app.services.model_discovery import CapabilityOptions
from app.services.ragflow import (
    DatasetInfo,
    DocumentFile,
    DocumentInfo,
    RagflowClientProtocol,
    RetrievedChunk,
    normalize_document_status,
)

logger = logging.getLogger(__name__)

RETRIEVAL_TEST_CHUNK_CHARACTERS = 2000
REPARSE_BATCH_SIZE = 50
STATUS_REFRESH_TIMEOUT_SECONDS = 25.0
RETRIEVAL_DATASET_BATCH_SIZE = 20
REPLAY_RETRIEVAL_DOCUMENT_BATCH_SIZE = 100


@dataclass(frozen=True)
class DocumentDownload:
    """鉴权后的原文件下载上下文。"""

    view: KnowledgeDocumentView
    file: DocumentFile | KnowledgeObjectRead
    status_code: int = 200
    content_range: str | None = None
    supports_ranges: bool = False


ALLOWED_SUFFIXES = {
    "pdf",
    "doc",
    "docx",
    "txt",
    "md",
    "markdown",
    "xls",
    "xlsx",
    "csv",
    "ppt",
    "pptx",
    "html",
    "htm",
    "eml",
    "msg",
}
RAGFLOW_PARSE_COMPLETED = "COMPLETED"


class KnowledgeService:
    """应用侧权限与状态为事实来源，RAGFlow 只负责解析和检索。"""

    def __init__(
        self,
        factory: async_sessionmaker[AsyncSession],
        settings: Settings,
        client: RagflowClientProtocol | None,
        native: NativeKnowledge | None = None,
        config_service: ConfigService | None = None,
    ) -> None:
        """绑定会话工厂、配置与 RAGFlow 客户端。

        Args:
            factory: 独立数据库会话工厂。
            settings: 知识库开关与检索限制。
            client: 旧引擎适配器，纯原生部署不创建。
            native: 原生知识库处理与检索服务。
        """
        self.factory = factory
        self.settings = settings
        self._client = client
        self.native = native
        self.config_service = config_service

    @property
    def client(self) -> RagflowClientProtocol:
        """仅已配置旧引擎时执行旧库请求。"""
        if self._client is None:
            raise ApplicationError("RAGFLOW_NOT_CONFIGURED", "旧知识库服务未启用或尚未配置", 503)
        return self._client

    def _native_service(self) -> NativeKnowledge:
        """在原生引擎缺少配置时返回明确错误。"""
        if self.native is None:
            raise ApplicationError("KNOWLEDGE_NATIVE_UNAVAILABLE", "原生知识库服务未配置", 503)
        return self.native

    @staticmethod
    def _kb_view(
        kb: KnowledgeBase,
        document_count: int = 0,
        chunk_count: int = 0,
        *,
        actions: set[KnowledgeLibraryAction] | None = None,
    ) -> KnowledgeBaseView:
        """把 ORM 记录转换为不暴露 RAGFlow ID 的公开视图。

        Args:
            kb: 知识库记录。
            document_count: 当前文档数。
            chunk_count: 当前累计 chunk 数。

        Returns:
            公开视图。
        """
        return KnowledgeBaseView(
            id=kb.id,
            name=kb.name,
            engine=kb.backend,
            migration_phase=kb.migration_phase,
            description=kb.description,
            visibility=kb.visibility,
            control_kind=kb.control_kind,
            control_owner=kb.control_owner,
            control_group_id=kb.control_group_id,
            can_manage="manage" in (actions or ()),
            capabilities=sorted(actions or set()),
            status=kb.status,
            error_code=kb.error_code,
            parser_settings=ParserSettings.from_config(kb.parser_config),
            parser_id=kb.parser_id,
            embedding_model=kb.embedding_model,
            embedding_revision=kb.embedding_revision,
            vector_rebuild_status=kb.vector_rebuild_status,
            retrieval_top_k=kb.retrieval_top_k,
            retrieval_threshold=kb.retrieval_threshold,
            answer_model_profile_id=kb.answer_model_profile_id,
            reranker_model_profile_id=kb.reranker_model_profile_id,
            inherit_reranker=bool((kb.parser_config or {}).get("inherit_reranker")),
            native_parse_settings=NativeParseSettings(
                max_chunk_characters=kb.native_chunk_characters,
                long_span_overlap_characters=kb.native_overlap_characters,
                visual_parse_enabled=kb.native_visual_enabled,
                visual_profile_id=kb.native_visual_profile_id,
                chunk_options=(kb.parser_config or {}).get("chunk_options"),
                image_policy=(kb.parser_config or {}).get("image_policy"),
                structure_enabled=(kb.parser_config or {}).get("structure_enabled", True),
                parent_characters=(kb.parser_config or {}).get("parent_characters", 1500),
            ),
            document_count=document_count,
            chunk_count=chunk_count,
            created_at=kb.created_at,
            updated_at=kb.updated_at,
        )

    @staticmethod
    def _document_view(doc: KnowledgeDocument) -> KnowledgeDocumentView:
        """把文档记录转换为不暴露 RAGFlow ID 的公开视图。

        Args:
            doc: 文档记录。

        Returns:
            公开视图。
        """
        return KnowledgeDocumentView(
            id=doc.id,
            kb_id=doc.kb_id,
            folder_id=doc.folder_id,
            restricted=doc.restricted,
            name=doc.name,
            version_number=doc.version_number,
            version_root_id=doc.version_root_id,
            is_current=doc.is_current,
            published_at=doc.published_at,
            change_summary=doc.change_summary,
            original_available=bool(
                doc.ragflow_document_id
                or doc.object_key
                and doc.status != "uploading"
                and doc.error_code != "KNOWLEDGE_OBJECT_WRITE_FAILED"
            ),
            preview_status=doc.preview_status,
            searchable=doc.is_current and (doc.active_run_id is not None or doc.status == "ready"),
            mime=doc.mime,
            size=doc.size,
            sha256=doc.sha256,
            status=doc.status,
            error_code=doc.error_code,
            progress=doc.progress,
            error_message=doc.error_message,
            chunk_count=doc.chunk_count,
            token_count=doc.token_count,
            created_at=doc.created_at,
            updated_at=doc.updated_at,
        )

    async def _role(self, session: AsyncSession, scope: ResourceScope) -> str:
        """复核成员资格并返回空间角色。

        Args:
            session: 独立会话。
            scope: 可信用户和空间。

        Returns:
            `admin` 或 `member`。
        """
        await require_membership(session, scope)
        role = await session.scalar(
            select(WorkspaceMembership.role).where(
                WorkspaceMembership.workspace_id == scope.workspace_id,
                WorkspaceMembership.user_id == scope.user_id,
                WorkspaceMembership.status == "active",
            )
        )
        if role is None:
            raise ApplicationError("WORKSPACE_ACCESS_DENIED", "无权访问该工作空间", 403)
        return str(role)

    @staticmethod
    def _require_read(kb: KnowledgeBase, scope: ResourceScope) -> None:
        """私有知识库对其他用户统一返回不存在。

        Args:
            kb: 知识库记录。
            scope: 当前可信身份。
        """
        if kb.visibility == "private" and kb.owner_user_id != scope.user_id:
            raise ApplicationError("KNOWLEDGE_NOT_FOUND", "知识库不存在", 404)

    @staticmethod
    def _require_manage(kb: KnowledgeBase, scope: ResourceScope, role: str) -> None:
        """私有库仅创建者可管理；空间库允许管理员或创建者管理。

        Args:
            kb: 知识库记录。
            scope: 当前可信身份。
            role: 当前空间角色。
        """
        if kb.visibility == "private":
            if kb.owner_user_id != scope.user_id:
                raise ApplicationError("KNOWLEDGE_NOT_FOUND", "知识库不存在", 404)
            return
        if role != "admin" and kb.owner_user_id != scope.user_id:
            raise ApplicationError("KNOWLEDGE_FORBIDDEN", "没有管理该知识库的权限", 403)

    @staticmethod
    def document_readable(scope: ResourceScope) -> ColumnElement[bool]:
        """统一过滤列表、统计和检索来源。"""
        root_id = func.coalesce(KnowledgeDocument.version_root_id, KnowledgeDocument.id)
        grant = (
            select(KnowledgeDocumentGrant.document_id)
            .where(
                KnowledgeDocumentGrant.document_id == root_id,
                KnowledgeDocumentGrant.workspace_id == scope.workspace_id,
                KnowledgeDocumentGrant.user_id == scope.user_id,
            )
            .exists()
        )
        return or_(KnowledgeDocument.restricted.is_(False), grant)

    async def require_library_action(
        self,
        session: AsyncSession,
        scope: ResourceScope,
        kb: KnowledgeBase,
        action: KnowledgeLibraryAction,
    ) -> None:
        """复核空间身份、库可见性及单项业务权限。"""
        role = await self._role(session, scope)
        if action != "read":
            await require_membership(session, scope, write=True)
        actions = await library_actions(session, kb, scope.user_id, role)
        if "read" not in actions:
            raise ApplicationError("KNOWLEDGE_NOT_FOUND", "知识库不存在", 404)
        if action not in actions:
            raise ApplicationError("KNOWLEDGE_FORBIDDEN", "没有执行该知识库操作的权限", 403)

    @staticmethod
    def controlled_version_visible(
        scope: ResourceScope,
        actions: set[KnowledgeLibraryAction],
    ) -> ColumnElement[bool]:
        """让版本列表、待处理列表和原件使用同一审核与历史条件。"""
        conditions: list[ColumnElement[bool]] = [
            and_(KnowledgeDocument.is_current.is_(True), KnowledgeDocument.published_at.is_not(None)),
        ]
        if "manage" in actions:
            return true()
        if "history" in actions or "publish" in actions:
            conditions.append(KnowledgeDocument.published_at.is_not(None))
        if "contribute" in actions:
            conditions.append(
                and_(
                    KnowledgeDocument.published_at.is_(None),
                    or_(
                        KnowledgeDocument.uploaded_by_user_id == scope.user_id,
                        KnowledgeDocument.editor_user_ids.contains([str(scope.user_id)]),
                    ),
                )
            )
        if "review" in actions:
            legacy_review = (
                select(DocumentControlRevision.document_id)
                .where(
                    DocumentControlRevision.workspace_id == scope.workspace_id,
                    DocumentControlRevision.reviewer_id == scope.user_id,
                    DocumentControlRevision.status == "review",
                    or_(
                        DocumentControlRevision.document_id == KnowledgeDocument.id,
                        DocumentControlRevision.expected_current_id == KnowledgeDocument.id,
                    ),
                    ~select(DocumentControlApprovalRun.id)
                    .where(
                        DocumentControlApprovalRun.document_id == KnowledgeDocument.id,
                        DocumentControlApprovalRun.status.in_(("review", "needs_reassignment")),
                    )
                    .exists(),
                )
                .correlate(KnowledgeDocument)
                .exists()
            )
            approval_task = (
                select(DocumentControlApprovalTask.id)
                .join(
                    DocumentControlApprovalRun,
                    DocumentControlApprovalRun.id == DocumentControlApprovalTask.run_id,
                )
                .where(
                    DocumentControlApprovalRun.document_id == KnowledgeDocument.id,
                    DocumentControlApprovalTask.assignee_id == scope.user_id,
                    DocumentControlApprovalTask.node_index == DocumentControlApprovalRun.current_node_index,
                    DocumentControlApprovalTask.status == "pending",
                    DocumentControlApprovalRun.status == "review",
                )
                .correlate(KnowledgeDocument)
                .exists()
            )
            conditions.append(or_(legacy_review, approval_task))
        if "publish" in actions:
            conditions.append(
                select(DocumentControlRevision.document_id)
                .where(
                    DocumentControlRevision.workspace_id == scope.workspace_id,
                    DocumentControlRevision.document_id == KnowledgeDocument.id,
                    DocumentControlRevision.status == "approved",
                )
                .correlate(KnowledgeDocument)
                .exists()
            )
        return or_(*conditions)

    @staticmethod
    def _require_content_write(kb: KnowledgeBase, *, controlled_draft: bool = False) -> None:
        """试切期间保留读取和撤权，冻结可能令旧库无法接管的内容写入。"""
        if kb.control_kind and not controlled_draft:
            raise ApplicationError("DOCUMENT_CONTROL_REQUIRED", "请从文控中心办理此操作", 409)
        if kb.migration_phase in READ_ONLY_MIGRATION_PHASES:
            raise ApplicationError("KNOWLEDGE_MIGRATION_READ_ONLY", "知识库正在核对切换数据，内容暂时只读", 409)
        if kb.vector_rebuild_status in {"queued", "building", "validating"}:
            raise ApplicationError("KNOWLEDGE_VECTOR_REBUILD_ACTIVE", "知识库正在重建向量索引，暂时不能修改内容", 409)

    async def start_vector_rebuild(
        self, scope: ResourceScope, kb_id: UUID, body: KnowledgeVectorRebuildRequest,
    ) -> KnowledgeVectorRebuildView:
        """为原生知识库创建候选向量索引，完成校验前保持旧绑定有效。"""
        native = self._native_service()
        async with self.factory() as session:
            current = await self._kb(session, scope, kb_id)
            await self.require_library_action(session, scope, current, "manage")
            if current.backend != "native" or current.status != "ready":
                raise ApplicationError("KNOWLEDGE_VECTOR_REBUILD_UNAVAILABLE", "仅已就绪的原生知识库支持向量重建", 409)
        if not await native.embedding_profiles.is_available(body.model.strip(), body.revision.strip()):
            raise ApplicationError("KNOWLEDGE_EMBEDDING_PROFILE_UNAVAILABLE", "该向量档案已停用，无法用于重建", 409)
        connection = await native.embedding_profiles.resolve(body.model.strip(), body.revision.strip())
        await native.vectors.embed(connection, ["knowledge vector rebuild connectivity check"])
        async with self.factory.begin() as session:
            kb = await self._kb(session, scope, kb_id, lock=True)
            await self.require_library_action(session, scope, kb, "manage")
            self._require_content_write(kb, controlled_draft=True)
            if kb.backend != "native" or kb.status != "ready":
                raise ApplicationError("KNOWLEDGE_VECTOR_REBUILD_UNAVAILABLE", "仅已就绪的原生知识库支持向量重建", 409)
            if (kb.embedding_model, kb.embedding_revision) == (connection.model, connection.revision):
                raise ApplicationError("KNOWLEDGE_VECTOR_REBUILD_UNCHANGED", "目标模型与当前模型相同", 409)
            documents = list(await session.scalars(
                select(KnowledgeDocument)
                .where(KnowledgeDocument.kb_id == kb.id, KnowledgeDocument.is_current.is_(True))
                .order_by(KnowledgeDocument.id)
                .with_for_update()
            ))
            eligible = [doc for doc in documents if doc.status not in {"deleting", "delete_failed"}]
            if any(doc.status != "ready" or doc.active_run_id is None for doc in eligible):
                raise ApplicationError(
                    "KNOWLEDGE_VECTOR_REBUILD_DOCUMENTS_PENDING",
                    "请先完成当前文件解析，再启动全库向量重建",
                    409,
                )
            job = KnowledgeVectorRebuildJob(
                kb_id=kb.id, workspace_id=scope.workspace_id, requested_by=scope.user_id,
                source_model=kb.embedding_model, source_revision=kb.embedding_revision,
                target_model=connection.model, target_revision=connection.revision,
                target_dimensions=connection.dimensions, status="queued", total_items=len(eligible),
            )
            session.add(job)
            await session.flush()
            for doc in eligible:
                source_run = await session.get(KnowledgeIndexRun, doc.active_run_id)
                if source_run is None or source_run.chunk_count is None:
                    raise ApplicationError("KNOWLEDGE_VECTOR_REBUILD_SOURCE_INVALID", "当前文件缺少有效索引快照", 409)
                session.add(KnowledgeVectorRebuildItem(
                    job_id=job.id, kb_id=kb.id, workspace_id=scope.workspace_id, document_id=doc.id,
                    source_run_id=source_run.id, source_sha256=doc.sha256,
                    expected_chunk_count=source_run.chunk_count, status="queued",
                ))
            kb.vector_rebuild_status = "queued" if eligible else "completed"
            if not eligible:
                kb.embedding_model, kb.embedding_revision = connection.model, connection.revision
                job.status = "completed"
                job.started_at = job.finished_at = datetime.now(UTC)
            await session.flush()
            return self._vector_rebuild_view(job, [
                KnowledgeVectorRebuildItemView(
                    document_id=doc.id, document_name=doc.name, status="queued",
                )
                for doc in eligible
            ])

    async def get_vector_rebuild(
        self, scope: ResourceScope, kb_id: UUID,
    ) -> KnowledgeVectorRebuildView | None:
        """读取最近一次重建任务，不公开其他知识库的任务状态。"""
        async with self.factory() as session:
            kb = await self._kb(session, scope, kb_id)
            await self.require_library_action(session, scope, kb, "read")
            job = await session.scalar(
                select(KnowledgeVectorRebuildJob)
                .where(
                    KnowledgeVectorRebuildJob.kb_id == kb.id,
                    KnowledgeVectorRebuildJob.workspace_id == scope.workspace_id,
                )
                .order_by(KnowledgeVectorRebuildJob.created_at.desc(), KnowledgeVectorRebuildJob.id.desc())
                .limit(1)
            )
            if job is None:
                return None
            rows = await session.execute(
                select(KnowledgeVectorRebuildItem, KnowledgeDocument.name)
                .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeVectorRebuildItem.document_id)
                .where(KnowledgeVectorRebuildItem.job_id == job.id)
                .order_by(KnowledgeDocument.name, KnowledgeVectorRebuildItem.document_id)
            )
            items = [
                KnowledgeVectorRebuildItemView(
                    document_id=item.document_id, document_name=name,
                    status=item.status, error_code=item.error_code,
                )
                for item, name in rows
            ]
            return self._vector_rebuild_view(job, items)

    @staticmethod
    def _vector_rebuild_view(
        job: KnowledgeVectorRebuildJob, items: list[KnowledgeVectorRebuildItemView] | None = None,
    ) -> KnowledgeVectorRebuildView:
        """转换任务行，避免向前端暴露服务地址或访问密钥。"""
        return KnowledgeVectorRebuildView(
            id=job.id, source_model=job.source_model, source_revision=job.source_revision,
            target_model=job.target_model, target_revision=job.target_revision, status=job.status,
            total_items=job.total_items, completed_items=job.completed_items, failed_items=job.failed_items,
            error_code=job.error_code, items=items or [], created_at=job.created_at, started_at=job.started_at,
            finished_at=job.finished_at,
        )

    async def _require_document_read(
        self, session: AsyncSession, scope: ResourceScope, kb: KnowledgeBase, doc: KnowledgeDocument
    ) -> None:
        """下载、详情和分块使用同一份显式授权。"""
        role = await self._role(session, scope)
        actions = await library_actions(session, kb, scope.user_id, role)
        if "read" not in actions:
            raise ApplicationError("DOCUMENT_NOT_FOUND", "文档不存在", 404)
        if kb.backend == "native" and (kb.status == "deleting" or doc.status == "deleting"):
            raise ApplicationError("DOCUMENT_NOT_FOUND", "文档不存在", 404)
        if kb.control_kind:
            # 受控文件可能刚被收窄，同一条查询复核名单和版本可见性。
            allowed = await session.scalar(
                select(KnowledgeDocument.id).where(
                    KnowledgeDocument.id == doc.id,
                    self.controlled_version_visible(scope, actions),
                    self.document_readable(scope),
                )
            )
            if allowed is None:
                raise ApplicationError("DOCUMENT_NOT_FOUND", "文档不存在", 404)
            return
        if doc.version_root_id and doc.published_at is None and "manage" not in actions:
            raise ApplicationError("DOCUMENT_NOT_FOUND", "文档不存在", 404)
        if doc.restricted and not await session.scalar(
            select(KnowledgeDocument.id).where(KnowledgeDocument.id == doc.id, self.document_readable(scope))
        ):
            raise ApplicationError("DOCUMENT_NOT_FOUND", "文档不存在", 404)

    @staticmethod
    def _dataset_for(kb: KnowledgeBase, doc: KnowledgeDocument) -> str | None:
        """受限文档只使用独立数据集，缺失配置时也不会回退到主数据集。"""
        return kb.restricted_dataset_id if doc.restricted else kb.ragflow_dataset_id

    async def _native_config_snapshot(self, kb: KnowledgeBase) -> dict[str, object]:
        """固定一次原生索引任务的模型与解析身份，不写入服务地址或凭据。"""
        policy = ImagePolicy.model_validate((kb.parser_config or {}).get("image_policy", {}))
        if policy.mode != "basic":
            if not self.config_service:
                raise ApplicationError("IMAGE_MODEL_UNAVAILABLE", "未配置模型服务", 409)
            defaults = (await self.config_service.capabilities()).defaults
            policy.resolve_defaults(defaults)
        visual_profile_id = kb.native_visual_profile_id
        options = ChunkOptions.model_validate((kb.parser_config or {}).get("chunk_options") or {})
        if options.skip_layout_service(policy.mode == "deep"):
            visual_profile_id = None
        elif visual_profile_id is None:
            profiles = await self._native_service().visual_profiles.view()
            if profiles.profile is not None and profiles.profile.enabled:
                visual_profile_id = profiles.active_profile_id
        return {
            "version": 1,
            "embedding_model": kb.embedding_model,
            "embedding_revision": kb.embedding_revision,
            "max_chunk_characters": kb.native_chunk_characters,
            "long_span_overlap_characters": kb.native_overlap_characters,
            "visual_parse_enabled": kb.native_visual_enabled,
            "chunk_options": (kb.parser_config or {}).get("chunk_options"),
            "structure_enabled": (kb.parser_config or {}).get("structure_enabled", True),
            "parent_characters": (kb.parser_config or {}).get("parent_characters", 1500),
            "visual_profile_id": visual_profile_id,
            **({"image_policy": policy.model_dump()} if policy.mode != "basic" else {}),
        }

    @staticmethod
    def library_enabled(legacy_enabled: bool) -> ColumnElement[bool]:
        """纯原生部署隐藏还依赖旧引擎的库，保留原记录用于恢复。"""
        if legacy_enabled:
            return true()
        return and_(
            KnowledgeBase.backend == "native",
            or_(
                KnowledgeBase.migration_phase.is_(None),
                KnowledgeBase.migration_phase.not_in(READ_ONLY_MIGRATION_PHASES),
            ),
        )

    async def _kb(
        self, session: AsyncSession, scope: ResourceScope, kb_id: UUID, *, lock: bool = False
    ) -> KnowledgeBase:
        """按空间加载知识库，不存在或不属当前空间统一返回 404。

        Args:
            session: 当前会话。
            scope: 可信用户和空间。
            kb_id: 知识库标识。

        Returns:
            知识库记录。
        """
        query = select(KnowledgeBase).where(
            KnowledgeBase.id == kb_id,
            KnowledgeBase.workspace_id == scope.workspace_id,
            self.library_enabled(self.settings.knowledge_legacy_enabled),
            library_visible(scope.user_id),
        )
        kb = await session.scalar(query.with_for_update() if lock else query)
        if kb is None:
            raise ApplicationError("KNOWLEDGE_NOT_FOUND", "知识库不存在", 404)
        return kb

    async def _document(self, session: AsyncSession, scope: ResourceScope, document_id: UUID) -> KnowledgeDocument:
        """加载当前空间文档，不信任前端传入的知识库归属。

        Args:
            session: 当前会话。
            scope: 可信用户和空间。
            document_id: 文档标识。

        Returns:
            文档记录。
        """
        doc = await session.scalar(
            select(KnowledgeDocument).where(
                KnowledgeDocument.id == document_id,
                KnowledgeDocument.workspace_id == scope.workspace_id,
            )
        )
        if doc is None:
            raise ApplicationError("DOCUMENT_NOT_FOUND", "文档不存在", 404)
        return doc

    @staticmethod
    def _folder_view(folder: KnowledgeFolder) -> KnowledgeFolderView:
        """仅公开目录结构，不包含任何文件权限信息。"""
        return KnowledgeFolderView(
            id=folder.id,
            kb_id=folder.kb_id,
            parent_id=folder.parent_id,
            name=folder.name,
            created_at=folder.created_at,
            updated_at=folder.updated_at,
        )

    @staticmethod
    async def _folder(session: AsyncSession, kb: KnowledgeBase, folder_id: UUID) -> KnowledgeFolder:
        """验证目录属于当前库，阻断跨库 ID 引用。"""
        folder = await session.scalar(
            select(KnowledgeFolder).where(
                KnowledgeFolder.id == folder_id,
                KnowledgeFolder.kb_id == kb.id,
                KnowledgeFolder.workspace_id == kb.workspace_id,
            )
        )
        if folder is None:
            raise ApplicationError("KNOWLEDGE_FOLDER_NOT_FOUND", "目录不存在", 404)
        return folder

    @staticmethod
    def _require_controlled_folder(kb: KnowledgeBase) -> None:
        """目录目前只服务于原生文控库。"""
        if not kb.control_kind or kb.backend != "native":
            raise ApplicationError("KNOWLEDGE_FOLDER_UNAVAILABLE", "该库暂不支持目录", 409)

    async def list_folders(self, scope: ResourceScope, kb_id: UUID) -> list[KnowledgeFolderView]:
        """仅向可读库成员提供目录树。"""
        async with self.factory() as session:
            kb = await self._kb(session, scope, kb_id)
            await self.require_library_action(session, scope, kb, "read")
            rows = await session.scalars(
                select(KnowledgeFolder)
                .where(
                    KnowledgeFolder.kb_id == kb_id,
                    KnowledgeFolder.workspace_id == scope.workspace_id,
                )
                .order_by(KnowledgeFolder.name, KnowledgeFolder.id)
            )
            return [self._folder_view(row) for row in rows]

    async def set_retrieval_settings(
        self,
        scope: ResourceScope,
        kb_id: UUID,
        body: KnowledgeRetrievalSettings,
    ) -> KnowledgeBaseView:
        """只修改受控库检索、回答和重排模型默认值，不触发解析或改动原件。"""
        async with self.factory() as session:
            current = await self._kb(session, scope, kb_id)
            await self.require_library_action(session, scope, current, "manage")
        profile_bindings = (
            (body.answer_model_profile_id, current.answer_model_profile_id),
            (body.reranker_model_profile_id, current.reranker_model_profile_id),
        )
        profile_ids = [(profile_id, profile_id == existing_id) for profile_id, existing_id in profile_bindings
                       if profile_id is not None]
        if profile_ids:
            if self.config_service is None:
                raise ApplicationError("KNOWLEDGE_MODEL_PROFILES_UNAVAILABLE", "知识库模型档案服务不可用", 503)
            for profile_id, already_bound in profile_ids:
                model_settings = await self.config_service.settings_for_enterprise_profile(
                    profile_id, require_available=not already_bound,
                )
                if profile_id == body.answer_model_profile_id and is_cross_encoder(model_settings.llm_model):
                    raise ApplicationError("INVALID_MODEL_ROLE", "重排专用模型不能作为问答模型", 422)
        async with self.factory.begin() as session:
            kb = await self._kb(session, scope, kb_id, lock=True)
            self._require_controlled_folder(kb)
            await self.require_library_action(session, scope, kb, "manage")
            self._require_content_write(kb, controlled_draft=True)
            kb.retrieval_top_k = body.top_k
            kb.retrieval_threshold = body.threshold
            kb.answer_model_profile_id = body.answer_model_profile_id
            kb.reranker_model_profile_id = body.reranker_model_profile_id
            kb.parser_config = {**(kb.parser_config or {}),
                                "inherit_reranker": body.inherit_reranker and not body.reranker_model_profile_id}
            kb.updated_at = datetime.now(UTC)
            await session.flush()
            role = await self._role(session, scope)
            stats = await self._kb_stats(session, scope, [kb.id])
            return self._kb_view(
                kb, *stats.get(kb.id, (0, 0)), actions=await library_actions(session, kb, scope.user_id, role)
            )

    async def set_native_parse_settings(
        self,
        scope: ResourceScope,
        kb_id: UUID,
        body: NativeParseSettings,
    ) -> KnowledgeBaseView:
        """保存之后索引任务使用的单库解析参数，不更改已有索引。"""
        async with self.factory.begin() as session:
            kb = await self._kb(session, scope, kb_id, lock=True)
            await self.require_library_action(session, scope, kb, "manage")
            self._require_content_write(kb, controlled_draft=True)
            if kb.backend != "native" or kb.status != "ready":
                raise ApplicationError("KNOWLEDGE_NATIVE_SETTINGS_UNAVAILABLE", "仅已就绪的原生知识库支持此配置", 409)
            if body.visual_profile_id is not None and not (
                body.chunk_options and body.chunk_options.skip_layout_service(
                    bool(body.image_policy and body.image_policy.mode == "deep")
                ) and kb.native_visual_profile_id == body.visual_profile_id
            ):
                options = await self._native_service().visual_profiles.view()
                selected = next((item for item in options.profiles if item.id == body.visual_profile_id), None)
                if selected is None or (
                    not selected.profile.enabled and kb.native_visual_profile_id != body.visual_profile_id
                ):
                    raise ApplicationError(
                        "KNOWLEDGE_VISUAL_PROFILE_UNAVAILABLE", "所选视觉解析档案不存在或未启用", 409
                    )
            if body.image_policy is not None:
                policy = body.image_policy
                if policy.mode != "basic":
                    if not self.config_service or not body.visual_parse_enabled:
                        raise ApplicationError("IMAGE_MODEL_UNAVAILABLE", "请先启用图片识别", 422)
                    capabilities = await self.config_service.capabilities()
                    resolved = policy.model_copy()
                    resolved.resolve_defaults(capabilities.defaults)
                    selected_models = {"ocr": resolved.ocr, "vision": resolved.vision}
                    for task, target in selected_models.items():
                        if target and not any(o.id == target and task in o.roles for o in capabilities.options):
                            raise ApplicationError("IMAGE_MODEL_UNAVAILABLE", "所选图片模型未开放或用途不符", 422)
                    if not any(selected_models.values()):
                        raise ApplicationError("IMAGE_MODEL_UNAVAILABLE", "请先配置 OCR 或视觉模型", 422)
                kb.parser_config = {**(kb.parser_config or {}), "image_policy": policy.model_dump()}
            kb.parser_config = {**(kb.parser_config or {}), "structure_enabled": body.structure_enabled,
                                "parent_characters": body.parent_characters}
            if body.chunk_options is not None:
                kb.parser_config = {**kb.parser_config, "chunk_options": body.chunk_options.model_dump()}
            kb.native_chunk_characters = body.max_chunk_characters
            kb.native_overlap_characters = body.long_span_overlap_characters
            kb.native_visual_enabled = body.visual_parse_enabled
            kb.native_visual_profile_id = body.visual_profile_id
            kb.updated_at = datetime.now(UTC)
            await session.flush()
            role = await self._role(session, scope)
            stats = await self._kb_stats(session, scope, [kb.id])
            return self._kb_view(
                kb, *stats.get(kb.id, (0, 0)), actions=await library_actions(session, kb, scope.user_id, role)
            )

    async def visual_profile_choices(self, scope: ResourceScope) -> KnowledgeVisualProfileChoices:
        """只向空间成员返回视觉档案身份，隐藏内部调用地址。"""
        async with self.factory() as session:
            await self._role(session, scope)
        view = await self._native_service().visual_profiles.view()
        return KnowledgeVisualProfileChoices(
            capabilities=await self.config_service.capabilities() if self.config_service else CapabilityOptions(),
            active_profile_id=view.active_profile_id,
            profiles=[
                KnowledgeVisualProfileChoice(
                    id=item.id,
                    model=item.profile.model,
                    revision=item.profile.revision,
                    source=item.source,
                    enabled=item.profile.enabled,
                )
                for item in view.profiles
            ],
        )

    async def create_folder(
        self,
        scope: ResourceScope,
        kb_id: UUID,
        body: KnowledgeFolderInput,
    ) -> KnowledgeFolderView:
        """序列化同库建目录，避免同级重名与跨库父目录。"""
        async with self.factory.begin() as session:
            kb = await self._kb(session, scope, kb_id, lock=True)
            self._require_controlled_folder(kb)
            await self.require_library_action(session, scope, kb, "contribute")
            self._require_content_write(kb, controlled_draft=True)
            depth = 1
            parent_id = body.parent_id
            while parent_id is not None:
                parent = await self._folder(session, kb, parent_id)
                depth += 1
                if depth > 8:
                    raise ApplicationError("KNOWLEDGE_FOLDER_DEPTH", "目录最多八级", 422)
                parent_id = parent.parent_id
            existing = await session.scalar(
                select(KnowledgeFolder.id).where(
                    KnowledgeFolder.kb_id == kb_id,
                    KnowledgeFolder.workspace_id == scope.workspace_id,
                    KnowledgeFolder.parent_id == body.parent_id,
                    func.lower(KnowledgeFolder.name) == body.name.lower(),
                )
            )
            if existing:
                raise ApplicationError("KNOWLEDGE_FOLDER_EXISTS", "同级目录已存在", 409)
            folder = KnowledgeFolder(
                kb_id=kb_id,
                workspace_id=scope.workspace_id,
                parent_id=body.parent_id,
                name=body.name,
            )
            session.add(folder)
            await session.flush()
            return self._folder_view(folder)

    async def rename_folder(
        self,
        scope: ResourceScope,
        kb_id: UUID,
        folder_id: UUID,
        name: str,
    ) -> KnowledgeFolderView:
        """库管理员重命名目录，保持文件归属与权限不变。"""
        async with self.factory.begin() as session:
            kb = await self._kb(session, scope, kb_id, lock=True)
            self._require_controlled_folder(kb)
            await self.require_library_action(session, scope, kb, "manage")
            self._require_content_write(kb, controlled_draft=True)
            folder = await self._folder(session, kb, folder_id)
            duplicate = await session.scalar(
                select(KnowledgeFolder.id).where(
                    KnowledgeFolder.kb_id == kb_id,
                    KnowledgeFolder.parent_id == folder.parent_id,
                    KnowledgeFolder.id != folder_id,
                    func.lower(KnowledgeFolder.name) == name.lower(),
                )
            )
            if duplicate:
                raise ApplicationError("KNOWLEDGE_FOLDER_EXISTS", "同级目录已存在", 409)
            folder.name = name
            folder.updated_at = datetime.now(UTC)
            await session.flush()
            return self._folder_view(folder)

    async def delete_folder(self, scope: ResourceScope, kb_id: UUID, folder_id: UUID) -> None:
        """仅删除空目录，禁止隐式移动或删除原件。"""
        async with self.factory.begin() as session:
            kb = await self._kb(session, scope, kb_id, lock=True)
            self._require_controlled_folder(kb)
            await self.require_library_action(session, scope, kb, "manage")
            self._require_content_write(kb, controlled_draft=True)
            folder = await self._folder(session, kb, folder_id)
            child = await session.scalar(select(KnowledgeFolder.id).where(KnowledgeFolder.parent_id == folder_id))
            file = await session.scalar(select(KnowledgeDocument.id).where(KnowledgeDocument.folder_id == folder_id))
            draft = await session.scalar(select(KnowledgeEditDraft.id).where(KnowledgeEditDraft.folder_id == folder_id))
            if child or file or draft:
                raise ApplicationError("KNOWLEDGE_FOLDER_NOT_EMPTY", "目录非空，不能删除", 409)
            await session.delete(folder)

    async def move_document_folder(
        self,
        scope: ResourceScope,
        document_id: UUID,
        folder_id: UUID | None,
    ) -> KnowledgeDocumentView:
        """同一逻辑文件所有版本一起移动，读取授权不变。"""
        async with self.factory.begin() as session:
            doc = await self._document(session, scope, document_id)
            kb = await self._kb(session, scope, doc.kb_id, lock=True)
            self._require_controlled_folder(kb)
            await self.require_library_action(session, scope, kb, "manage")
            self._require_content_write(kb, controlled_draft=True)
            await self._require_document_read(session, scope, kb, doc)
            if folder_id is not None:
                await self._folder(session, kb, folder_id)
            root_id = doc.version_root_id or doc.id
            await session.execute(
                update(KnowledgeDocument)
                .where(
                    KnowledgeDocument.kb_id == kb.id,
                    KnowledgeDocument.workspace_id == scope.workspace_id,
                    or_(KnowledgeDocument.id == root_id, KnowledgeDocument.version_root_id == root_id),
                )
                .values(folder_id=folder_id)
            )
            await session.execute(
                update(KnowledgeEditDraft)
                .where(
                    KnowledgeEditDraft.kb_id == kb.id,
                    KnowledgeEditDraft.workspace_id == scope.workspace_id,
                    KnowledgeEditDraft.root_document_id == root_id,
                    KnowledgeEditDraft.status != "frozen",
                )
                .values(folder_id=folder_id)
            )
            await session.refresh(doc)
            return self._document_view(doc)

    async def move_documents_folder(
        self,
        scope: ResourceScope,
        kb_id: UUID,
        body: KnowledgeDocumentBatchFolder,
    ) -> int:
        """先验证整批文件，再原子移动每个版本链及其未冻结工作稿。"""
        async with self.factory.begin() as session:
            kb = await self._kb(session, scope, kb_id, lock=True)
            self._require_controlled_folder(kb)
            await self.require_library_action(session, scope, kb, "manage")
            self._require_content_write(kb, controlled_draft=True)
            if body.folder_id is not None:
                await self._folder(session, kb, body.folder_id)
            roots: set[UUID] = set()
            for document_id in body.document_ids:
                doc = await self._document(session, scope, document_id)
                if doc.kb_id != kb_id:
                    raise ApplicationError("DOCUMENT_NOT_FOUND", "文档不存在", 404)
                await self._require_document_read(session, scope, kb, doc)
                roots.add(doc.version_root_id or doc.id)
            if len(roots) != len(body.document_ids):
                raise ApplicationError("KNOWLEDGE_BATCH_DUPLICATE", "不能重复选择同一文件的不同版本", 422)
            await session.execute(
                update(KnowledgeDocument)
                .where(
                    KnowledgeDocument.kb_id == kb_id,
                    KnowledgeDocument.workspace_id == scope.workspace_id,
                    or_(KnowledgeDocument.id.in_(roots), KnowledgeDocument.version_root_id.in_(roots)),
                )
                .values(folder_id=body.folder_id)
            )
            await session.execute(
                update(KnowledgeEditDraft)
                .where(
                    KnowledgeEditDraft.kb_id == kb_id,
                    KnowledgeEditDraft.workspace_id == scope.workspace_id,
                    KnowledgeEditDraft.root_document_id.in_(roots),
                    KnowledgeEditDraft.status != "frozen",
                )
                .values(folder_id=body.folder_id)
            )
            return len(roots)

    async def _kb_stats(
        self, session: AsyncSession, scope: ResourceScope, kb_ids: list[UUID]
    ) -> dict[UUID, tuple[int, int]]:
        """实时聚合知识库的文档数与 chunk 数。

        Args:
            session: 当前会话。
            scope: 可信用户和空间。
            kb_ids: 待统计的知识库。

        Returns:
            `kb_id -> (document_count, chunk_count)`。
        """
        if not kb_ids:
            return {}
        rows = (
            await session.execute(
                select(
                    KnowledgeDocument.kb_id,
                    func.count(KnowledgeDocument.id),
                    func.coalesce(func.sum(KnowledgeDocument.chunk_count), 0),
                )
                .where(
                    KnowledgeDocument.workspace_id == scope.workspace_id,
                    KnowledgeDocument.kb_id.in_(kb_ids),
                    KnowledgeDocument.status.not_in(("deleting", "delete_failed")),
                    KnowledgeDocument.is_current.is_(True),
                    self.document_readable(scope),
                )
                .group_by(KnowledgeDocument.kb_id)
            )
        ).all()
        return {kb_id: (int(count), int(chunks)) for kb_id, count, chunks in rows}

    async def create(self, scope: ResourceScope, body: KnowledgeBaseInput) -> KnowledgeBaseView:
        """先创建应用记录，再创建 RAGFlow dataset 并写入配置。

        Args:
            scope: 可信用户和空间。
            body: 知识库输入。

        Returns:
            已就绪的知识库。
        """
        if not self.settings.knowledge_enabled:
            raise ApplicationError("KNOWLEDGE_DISABLED", "知识库功能未启用", 503)
        use_native = self.settings.knowledge_native_enabled
        control_owner = body.control_owner.strip()
        if bool(body.control_kind) != bool(control_owner or body.control_group_id):
            raise ApplicationError("DOCUMENT_CONTROL_OWNER_REQUIRED", "请同时填写受控库分类和负责部门", 422)
        if body.control_kind and (not use_native or body.visibility != "workspace"):
            raise ApplicationError("DOCUMENT_CONTROL_NATIVE_REQUIRED", "受控库需要启用原生共享知识库", 422)
        if body.permissions is not None and not body.control_kind:
            raise ApplicationError("DOCUMENT_CONTROL_REQUIRED", "仅受控库支持库角色配置", 409)
        embedding_profiles = self._native_service().embedding_profiles if use_native else None
        embedding = await embedding_profiles.active() if embedding_profiles is not None else None
        if embedding_profiles is not None and (body.embedding_model or body.embedding_revision):
            if not body.embedding_model or not body.embedding_revision:
                raise ApplicationError("KNOWLEDGE_EMBEDDING_INVALID", "请选择完整的向量模型及修订", 422)
            if not await embedding_profiles.is_available(body.embedding_model, body.embedding_revision):
                raise ApplicationError(
                    "KNOWLEDGE_EMBEDDING_PROFILE_UNAVAILABLE", "该向量档案已停用，无法用于新知识库", 409,
                )
            embedding = await embedding_profiles.resolve(body.embedding_model, body.embedding_revision)
        if embedding is not None:
            if not embedding.url or not embedding.model:
                raise ApplicationError("KNOWLEDGE_EMBEDDING_NOT_CONFIGURED", "请先在后台配置知识库向量模型", 503)
        parser_id = body.parser_id or self.settings.ragflow_parser_id
        async with self.factory.begin() as session:
            role = await self._role(session, scope)
            if body.visibility == "workspace" and role != "admin":
                raise ApplicationError("KNOWLEDGE_FORBIDDEN", "仅空间管理员可以创建空间知识库", 403)
            if body.control_group_id is not None:
                group = await session.scalar(
                    select(KnowledgeMemberGroup)
                    .where(
                        KnowledgeMemberGroup.id == body.control_group_id,
                        KnowledgeMemberGroup.workspace_id == scope.workspace_id,
                        KnowledgeMemberGroup.kind == body.control_kind,
                    )
                    .with_for_update(read=True)
                )
                if group is None:
                    raise ApplicationError("KNOWLEDGE_GROUP_NOT_FOUND", "请选择同类的本空间成员组", 422)
                control_owner = group.name
            kb = KnowledgeBase(
                workspace_id=scope.workspace_id,
                owner_user_id=scope.user_id,
                name=body.name,
                description=body.description,
                visibility=body.visibility,
                control_kind=body.control_kind,
                control_owner=control_owner,
                control_group_id=body.control_group_id,
                document_control_config=(
                    {
                        "publish_mode": "direct",
                        "nodes": [],
                        "release_mode": "manual",
                        "allow_scheduled_release": True,
                        "require_publisher_distinct": True,
                        "require_acknowledgment": False,
                        "auto_release_actor_id": None,
                        "auto_release_recipient_ids": [],
                        "_version": 0,
                    }
                    if body.control_kind and body.control_publish_mode == "direct"
                    else {}
                ),
                status="ready" if use_native else "creating",
                backend="native" if use_native else "ragflow",
                embedding_revision=embedding.revision if embedding is not None else "",
                parser_id=parser_id,
                parse_type=self.settings.ragflow_parse_type,
                parser_config=body.parser_settings.component_config(),
                embedding_model=(
                    embedding.model
                    if embedding is not None
                    else body.embedding_model or self.settings.ragflow_embedding_model
                ),
            )
            session.add(kb)
            try:
                await session.flush()
            except IntegrityError as exc:
                if "uq_knowledge_bases_control_name" not in str(exc.orig):
                    raise
                raise ApplicationError("DOCUMENT_CONTROL_LIBRARY_DUPLICATE", "同类受控库已有该名称", 409) from exc
            if body.permissions is not None:
                await store_library_permissions(session, kb, scope.user_id, body.permissions)
                await session.flush()
            if use_native:
                return self._kb_view(kb, actions=await library_actions(session, kb, scope.user_id, role))
            kb_id = kb.id
        created: DatasetInfo | None = None
        try:
            created = await self.client.create_dataset(
                body.name,
                parser_id,
                self.settings.ragflow_parse_type,
                body.embedding_model or self.settings.ragflow_embedding_model,
                body.language or self.settings.ragflow_language,
            )
            config = body.parser_settings.merged_into(created.parser_config)
            await self.client.update_dataset(
                created.dataset_id,
                parser_id,
                self.settings.ragflow_parse_type,
                config,
                body.embedding_model or self.settings.ragflow_embedding_model,
            )
        except ApplicationError as exc:
            await self._discard_dataset(created)
            await self._kb_failed(kb_id, exc.code)
            raise
        except Exception as exc:
            await self._discard_dataset(created)
            await self._kb_failed(kb_id, "KNOWLEDGE_CREATE_FAILED")
            logger.error("knowledge_create_failed", extra={"kb_id": str(kb_id), "error_type": type(exc).__name__})
            raise ApplicationError("KNOWLEDGE_CREATE_FAILED", "知识库创建失败，请重试", 502) from exc
        async with self.factory.begin() as session:
            stored = await session.get(KnowledgeBase, kb_id)
            if stored is None:
                raise ApplicationError("KNOWLEDGE_NOT_FOUND", "知识库不存在", 404)
            stored.status = "ready"
            stored.ragflow_dataset_id = created.dataset_id
            # 保留创建时选择的模型标识，后续更换租户默认模型不影响该库。
            stored.embedding_model = stored.embedding_model or created.embedding_model
            stored.parser_config = config
            stored.error_code = None
            stored.updated_at = datetime.now(UTC)
            await session.flush()
            return self._kb_view(stored, actions={"read", "manage"})

    async def list_bases(self, scope: ResourceScope, offset: int, limit: int) -> list[KnowledgeBaseView]:
        """列出当前用户可读的知识库。

        Args:
            scope: 可信用户和空间。
            offset: 分页偏移。
            limit: 页面大小。

        Returns:
            空间知识库与自己的私有知识库。
        """
        async with self.factory() as session:
            role = await self._role(session, scope)
            rows = list(
                await session.scalars(
                    select(KnowledgeBase)
                    .where(
                        KnowledgeBase.workspace_id == scope.workspace_id,
                        self.library_enabled(self.settings.knowledge_legacy_enabled),
                        or_(KnowledgeBase.backend != "native", KnowledgeBase.status != "deleting"),
                        library_visible(scope.user_id),
                    )
                    .order_by(KnowledgeBase.updated_at.desc(), KnowledgeBase.id.desc())
                    .offset(offset)
                    .limit(limit)
                )
            )
            stats = await self._kb_stats(session, scope, [row.id for row in rows])
            return [
                self._kb_view(
                    row, *stats.get(row.id, (0, 0)), actions=await library_actions(session, row, scope.user_id, role)
                )
                for row in rows
            ]

    async def get(self, scope: ResourceScope, kb_id: UUID) -> KnowledgeBaseView:
        """读取知识库详情。

        Args:
            scope: 可信用户和空间。
            kb_id: 知识库标识。

        Returns:
            公开视图。
        """
        async with self.factory() as session:
            role = await self._role(session, scope)
            kb = await self._kb(session, scope, kb_id)
            self._require_read(kb, scope)
            stats = await self._kb_stats(session, scope, [kb.id])
            return self._kb_view(
                kb, *stats.get(kb.id, (0, 0)), actions=await library_actions(session, kb, scope.user_id, role)
            )

    async def permissions(
        self,
        scope: ResourceScope,
        kb_id: UUID,
        body: KnowledgeLibraryPermissions | None = None,
    ) -> KnowledgeLibraryPermissionsView:
        """以库管理角色读取或修改当前库的授权策略。"""
        async with self.factory.begin() as session:
            kb = await self._kb(session, scope, kb_id, lock=body is not None)
            await self.require_library_action(session, scope, kb, "manage")
            if not kb.control_kind:
                raise ApplicationError("DOCUMENT_CONTROL_REQUIRED", "仅受控库支持库角色配置", 409)
            if body is not None:
                await require_membership(session, scope, write=True)
                await store_library_permissions(session, kb, scope.user_id, body)
                await session.flush()
            return await permission_view(session, kb)

    async def set_online_editing(self, scope: ResourceScope, kb_id: UUID, enabled: bool) -> None:
        """独立调整试点开关，避免重写现有授权或在办审批。"""
        async with self.factory.begin() as session:
            await require_membership(session, scope, write=True)
            kb = await self._kb(session, scope, kb_id, lock=True)
            await self.require_library_action(session, scope, kb, "manage")
            if kb.control_kind is None or kb.backend != "native":
                raise ApplicationError("DOCUMENT_CONTROL_REQUIRED", "仅原生受控库支持在线编辑设置", 409)
            if kb.online_editing_enabled != enabled:
                kb.online_editing_enabled = enabled
                session.add(
                    KnowledgePermissionAudit(
                        workspace_id=kb.workspace_id,
                        actor_id=scope.user_id,
                        target_id=kb.id,
                        action="editor_toggled",
                        details={"enabled": enabled},
                    )
                )

    async def permission_directory(self, scope: ResourceScope) -> KnowledgePermissionSubjects:
        """建库前仅允许空间管理员查询授权对象。"""
        async with self.factory() as session:
            if await self._role(session, scope) != "admin":
                raise ApplicationError("KNOWLEDGE_FORBIDDEN", "仅空间管理员可查看工作空间授权目录", 403)
            return await permission_subjects(session, scope.workspace_id)

    async def save_permission_group(
        self,
        scope: ResourceScope,
        body: KnowledgePermissionGroupInput,
        group_id: UUID | None = None,
    ) -> KnowledgePermissionGroupView:
        """只允许空间管理员维护本空间的部门组和项目组。"""
        async with self.factory.begin() as session:
            await require_membership(session, scope, write=True)
            if await self._role(session, scope) != "admin":
                raise ApplicationError("KNOWLEDGE_FORBIDDEN", "仅空间管理员可以维护成员组", 403)
            return await store_group(session, scope.workspace_id, scope.user_id, body, group_id)

    async def update(self, scope: ResourceScope, kb_id: UUID, body: KnowledgeBaseInput) -> KnowledgeBaseView:
        """更新知识库；解析配置变化时同步 RAGFlow。

        Args:
            scope: 可信用户和空间。
            kb_id: 知识库标识。
            body: 完整更新输入。

        Returns:
            更新后的公开视图。
        """
        async with self.factory.begin() as session:
            role = await self._role(session, scope)
            kb = await self._kb(session, scope, kb_id, lock=True)
            await self.require_library_action(session, scope, kb, "manage")
            self._require_content_write(kb, controlled_draft=True)
            if body.permissions is not None:
                raise ApplicationError("KNOWLEDGE_PERMISSION_UPDATE_REQUIRED", "请通过库权限接口更新授权范围", 422)
            if kb.control_kind and body.visibility != kb.visibility:
                raise ApplicationError("KNOWLEDGE_PERMISSION_UPDATE_REQUIRED", "请通过库权限接口更新授权范围", 422)
            if not kb.control_kind and body.visibility == "workspace" and role != "admin":
                raise ApplicationError("KNOWLEDGE_FORBIDDEN", "仅空间管理员可以发布空间知识库", 403)
            if body.embedding_model and body.embedding_model != kb.embedding_model:
                raise ApplicationError("EMBEDDING_MODEL_IMMUTABLE", "首版不支持修改 embedding 模型", 409)
            previous_config = dict(kb.parser_config or {})
            parser_id = body.parser_id or kb.parser_id
            parse_type = kb.parse_type
            new_config = body.parser_settings.merged_into(previous_config)
            config_changed = new_config != previous_config
            parser_changed = parser_id != kb.parser_id
            new_metadata = (body.name, body.description, body.visibility)
            metadata_changed = new_metadata != (kb.name, kb.description, kb.visibility)
            if kb.backend == "ragflow" and (config_changed or parser_changed):
                for dataset_id in (kb.ragflow_dataset_id, kb.restricted_dataset_id):
                    if dataset_id:
                        await self.client.update_dataset(dataset_id, parser_id, parse_type, new_config)
            kb.name = body.name
            kb.description = body.description
            kb.visibility = body.visibility
            kb.parser_id = parser_id
            if config_changed:
                kb.parser_config = new_config
                kb.config_version += 1
            if metadata_changed or config_changed or parser_changed:
                record_change(
                    session,
                    kb,
                    "library_updated",
                    {
                        "name": kb.name,
                        "description": kb.description,
                        "visibility": kb.visibility,
                        "parser_id": kb.parser_id,
                        "parse_type": kb.parse_type,
                        "parser_config": kb.parser_config,
                    },
                )
            kb.updated_at = datetime.now(UTC)
            await session.flush()
            stats = await self._kb_stats(session, scope, [kb.id])
            return self._kb_view(
                kb, *stats.get(kb.id, (0, 0)), actions=await library_actions(session, kb, scope.user_id, role)
            )

    async def delete(self, scope: ResourceScope, kb_id: UUID) -> None:
        """删除知识库；RAGFlow 删除失败时保留失败状态。

        Args:
            scope: 可信用户和空间。
            kb_id: 知识库标识。
        """
        failure: ApplicationError | None = None
        async with self.factory.begin() as session:
            role = await self._role(session, scope)
            kb = await self._kb(session, scope, kb_id, lock=True)
            self._require_manage(kb, scope, role)
            self._require_content_write(kb)
            if kb.backend == "native":
                # 业务删除立即撤下来源。保留原件、索引标识供历史对账和后续保留策略使用。
                if kb.status != "deleting":
                    record_change(session, kb, "library_deleted", {})
                kb.status = "deleting"
                kb.updated_at = datetime.now(UTC)
                return
            for field in ("restricted_dataset_id", "ragflow_dataset_id"):
                dataset_id = getattr(kb, field)
                if not dataset_id:
                    continue
                try:
                    await self.client.delete_dataset(dataset_id)
                except ApplicationError as exc:
                    failure = exc
                    break
                setattr(kb, field, None)
            if failure:
                # 提交已删除的数据集状态，以便重试时只处理还存在的映射。
                kb.status = "delete_failed"
                kb.error_code = failure.code
                kb.updated_at = datetime.now(UTC)
            else:
                await session.delete(kb)
        if failure:
            raise failure

    async def list_access_members(
        self, scope: ResourceScope, kb_id: UUID, query: str, offset: int, limit: int
    ) -> list[KnowledgeAccessMember]:
        """列出有资格读取本库的成员，供上传或维护文件读取名单。"""
        async with self.factory() as session:
            kb = await self._kb(session, scope, kb_id)
            if kb.control_kind:
                role = await self._role(session, scope)
                actions = await library_actions(session, kb, scope.user_id, role)
                if not {"manage", "contribute"}.intersection(actions):
                    raise ApplicationError("KNOWLEDGE_FORBIDDEN", "无权为该知识库指定文件读者", 403)
            else:
                await self.require_library_action(session, scope, kb, "manage")
            members = (
                select(User)
                .join(WorkspaceMembership)
                .where(
                    WorkspaceMembership.workspace_id == scope.workspace_id,
                    WorkspaceMembership.status == "active",
                    User.status == "active",
                )
            )
            if kb.control_kind:
                members = members.where(
                    select(KnowledgeBase.id)
                    .where(
                        KnowledgeBase.id == kb.id,
                        library_visible(WorkspaceMembership.user_id),
                    )
                    .correlate(WorkspaceMembership)
                    .exists()
                )
            if query.strip():
                search = query.strip()
                members = members.where(
                    or_(
                        User.username.icontains(search, autoescape=True),
                        User.display_name.icontains(search, autoescape=True),
                    )
                )
            rows = await session.scalars(members.order_by(User.username).offset(offset).limit(limit))
            return [
                KnowledgeAccessMember(id=row.id, username=row.username, display_name=row.display_name) for row in rows
            ]

    @staticmethod
    async def _validate_readers(
        session: AsyncSession,
        scope: ResourceScope,
        users: set[UUID],
        kb: KnowledgeBase,
    ) -> None:
        """只接受当前空间且已通过库访问范围的有效成员。"""
        if not users:
            return
        query = (
            select(WorkspaceMembership.user_id)
            .join(User)
            .where(
                WorkspaceMembership.workspace_id == scope.workspace_id,
                WorkspaceMembership.user_id.in_(users),
                WorkspaceMembership.status == "active",
                User.status == "active",
            )
        )
        if kb.control_kind:
            query = query.where(
                select(KnowledgeBase.id)
                .where(
                    KnowledgeBase.id == kb.id,
                    library_visible(WorkspaceMembership.user_id),
                )
                .correlate(WorkspaceMembership)
                .exists()
            )
        active = await session.scalars(query)
        if set(active) != users:
            raise ApplicationError("DOCUMENT_READERS_INVALID", "只能授权当前空间中的有效成员", 422)

    async def document_readers(
        self, scope: ResourceScope, document_id: UUID, new_readers: DocumentReaders | None = None
    ) -> DocumentReaders:
        """读取或原子替换同一文件各版本的完整读者名单。"""
        async with self.factory.begin() as session:
            doc = await self._document(session, scope, document_id)
            kb = await self._kb(session, scope, doc.kb_id, lock=new_readers is not None)
            await self.require_library_action(session, scope, kb, "manage")
            if new_readers is not None and kb.control_kind:
                self._require_content_write(kb, controlled_draft=True)
                refreshed = await session.scalar(
                    select(KnowledgeDocument)
                    .where(
                        KnowledgeDocument.id == doc.id,
                    )
                    .execution_options(populate_existing=True)
                )
                if refreshed is None:
                    raise ApplicationError("DOCUMENT_NOT_FOUND", "文档不存在", 404)
                doc = refreshed
            can_restrict = bool(
                kb.control_kind
                and kb.backend == "native"
                and kb.visibility == "workspace"
                and doc.object_key
                and doc.status not in {"uploading", "deleting", "delete_failed"}
            )
            if not doc.restricted and not can_restrict:
                raise ApplicationError("DOCUMENT_ACCESS_INHERITED", "该文件继承知识库权限", 409)
            root_id = doc.version_root_id or doc.id
            current_readers = set(
                await session.scalars(
                    select(KnowledgeDocumentGrant.user_id).where(
                        KnowledgeDocumentGrant.document_id == root_id,
                        KnowledgeDocumentGrant.workspace_id == scope.workspace_id,
                    )
                )
            )
            if new_readers is None:
                return DocumentReaders(user_ids=sorted(current_readers))
            users = set(new_readers.user_ids)
            await self._validate_readers(session, scope, users, kb)
            restricted_before = doc.restricted
            if restricted_before and users == current_readers:
                return DocumentReaders(user_ids=sorted(users))
            if not restricted_before:
                await self._require_restricted_capacity(session, kb.id)
                # 根版本保管白名单，各物理版本在同一事务内收窄。
                await session.execute(
                    update(KnowledgeDocument)
                    .where(
                        KnowledgeDocument.kb_id == kb.id,
                        KnowledgeDocument.workspace_id == scope.workspace_id,
                        or_(KnowledgeDocument.id == root_id, KnowledgeDocument.version_root_id == root_id),
                    )
                    .values(restricted=True),
                )
            await session.execute(
                delete(KnowledgeDocumentGrant).where(
                    KnowledgeDocumentGrant.document_id == root_id,
                    KnowledgeDocumentGrant.workspace_id == scope.workspace_id,
                )
            )
            session.add_all(
                [
                    KnowledgeDocumentGrant(document_id=root_id, user_id=user, workspace_id=scope.workspace_id)
                    for user in sorted(users)
                ]
            )
            readers = [str(user) for user in sorted(users)]
            if kb.control_kind:
                session.add(
                    KnowledgePermissionAudit(
                        workspace_id=scope.workspace_id,
                        actor_id=scope.user_id,
                        target_id=root_id,
                        action="readers_updated",
                        details={
                            "restricted_before": restricted_before,
                            "readers": readers,
                            "previous_readers": [str(user) for user in sorted(current_readers)],
                        },
                    )
                )
            record_change(session, kb, "readers_updated", {"readers": readers}, root_id)
            return DocumentReaders(user_ids=sorted(users))

    @staticmethod
    async def _require_restricted_capacity(session: AsyncSession, kb_id: UUID) -> None:
        """以逻辑文件为单位计算访问名单限额，历史版本共享同一份名单。"""
        root_id = func.coalesce(KnowledgeDocument.version_root_id, KnowledgeDocument.id)
        count = await session.scalar(
            select(func.count(root_id.distinct())).where(
                KnowledgeDocument.kb_id == kb_id,
                KnowledgeDocument.restricted.is_(True),
            )
        )
        if (count or 0) >= MAX_RESTRICTED_DOCUMENTS:
            raise ApplicationError(
                "DOCUMENT_RESTRICTED_LIMIT",
                f"每个知识库最多保存 {MAX_RESTRICTED_DOCUMENTS} 份受限文档",
                409,
            )

    async def _restricted_dataset(self, kb: KnowledgeBase) -> str:
        """在持有知识库行锁时初始化受限数据集，避免并发上传重复创建。"""
        if kb.restricted_dataset_id:
            return kb.restricted_dataset_id
        if not kb.embedding_model and kb.ragflow_dataset_id:
            # 旧库未保存模型标识，受限数据集应继承旧库的模型。
            kb.embedding_model = await self.client.dataset_embedding_model(kb.ragflow_dataset_id)
        created = await self.client.create_dataset(
            f"EA-restricted-{kb.id}", kb.parser_id, kb.parse_type, kb.embedding_model, self.settings.ragflow_language
        )
        try:
            config = ParserSettings.from_config(kb.parser_config).merged_into(created.parser_config)
            await self.client.update_dataset(created.dataset_id, kb.parser_id, kb.parse_type, config)
        except Exception:
            await self._discard_dataset(created)
            raise
        kb.restricted_dataset_id = created.dataset_id
        return created.dataset_id

    async def upload(
        self,
        scope: ResourceScope,
        kb_id: UUID,
        filename: str,
        content: bytes,
        content_type: str,
        readers: DocumentReaders | None = None,
        *,
        version_of: UUID | None = None,
        change_summary: str = "",
        idempotency_key: str | None = None,
        expected_current_id: UUID | None = None,
        enforce_expected_current: bool = False,
        editor_user_ids: tuple[UUID, ...] = (),
        folder_id: UUID | None = None,
    ) -> KnowledgeDocumentView:
        """上传后立即写文档级解析配置并触发解析。

        Args:
            scope: 可信用户和空间。
            kb_id: 知识库标识。
            filename: 文件名。
            content: 文件内容。
            content_type: MIME 类型。
            readers: 受限上传的指定读者；缺省时继承知识库。

        Returns:
            已进入解析状态的文档。
        """
        suffix = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        if suffix not in ALLOWED_SUFFIXES:
            raise ApplicationError("KNOWLEDGE_FILE_TYPE", "不支持该文件类型", 422)
        if len(content) > self.settings.knowledge_max_file_bytes:
            raise ApplicationError("KNOWLEDGE_FILE_TOO_LARGE", "文件超过允许大小", 413)
        digest = hashlib.sha256(content).hexdigest()
        async with self.factory.begin() as session:
            role = await self._role(session, scope)
            kb = await self._kb(session, scope, kb_id, lock=True)
            if kb.control_kind:
                await self.require_library_action(session, scope, kb, "contribute")
            else:
                self._require_manage(kb, scope, role)
            self._require_content_write(kb, controlled_draft=True)
            is_native = kb.backend == "native"
            if kb.status != "ready" or not (is_native or kb.ragflow_dataset_id):
                raise ApplicationError("KNOWLEDGE_NOT_READY", "知识库尚未就绪", 409)
            if is_native:
                self._native_service()
            if version_of is not None and not is_native:
                raise ApplicationError("DOCUMENT_VERSION_UNAVAILABLE", "此知识库仍由旧引擎提供服务", 409)
            dataset_id = kb.ragflow_dataset_id
            users: set[UUID] = set()
            if readers is not None:
                if kb.visibility != "workspace":
                    raise ApplicationError("DOCUMENT_READERS_PRIVATE_BASE", "仅空间知识库支持指定成员", 422)
                users.update(readers.user_ids)
                if scope.user_id not in users:
                    raise ApplicationError("DOCUMENT_UPLOADER_READ_REQUIRED", "上传受限文件时请将自己加入名单", 422)
                await self._validate_readers(session, scope, users, kb)
                await self._require_restricted_capacity(session, kb.id)
                if not is_native:
                    dataset_id = await self._restricted_dataset(kb)
            root_id = None
            version_number = 1
            inherited_restriction = readers is not None
            if version_of is not None:
                parent = await self._document(session, scope, version_of)
                if parent.kb_id != kb.id:
                    raise ApplicationError("DOCUMENT_NOT_FOUND", "文档不存在", 404)
                await self._require_document_read(session, scope, kb, parent)
                root_id = parent.version_root_id or parent.id
                folder_id = parent.folder_id
                inherited_restriction = parent.restricted
                maximum = await session.scalar(
                    select(func.max(KnowledgeDocument.version_number)).where(
                        KnowledgeDocument.version_root_id == root_id,
                    )
                )
                version_number = (maximum or 1) + 1
            elif folder_id is not None:
                self._require_controlled_folder(kb)
                await self._folder(session, kb, folder_id)
            parser_id = kb.parser_id
            parse_type = kb.parse_type
            config = ParserSettings.from_config(kb.parser_config).merged_into(kb.parser_config)
            previous = None
            if is_native and idempotency_key is not None:
                previous = await session.scalar(
                    select(KnowledgeDocument).where(
                        KnowledgeDocument.kb_id == kb.id,
                        KnowledgeDocument.uploaded_by_user_id == scope.user_id,
                        KnowledgeDocument.upload_idempotency_key == idempotency_key,
                    )
                )
            if previous is not None:
                original_restriction = previous.restricted
                first_acl_change = None
                if kb.control_kind and previous.version_root_id is None:
                    # 上传重试使用首次提交的范围，后续改权限不能重写上传意图。
                    first_acl_change = await session.scalar(
                        select(KnowledgePermissionAudit.details)
                        .where(
                            KnowledgePermissionAudit.workspace_id == scope.workspace_id,
                            KnowledgePermissionAudit.target_id == previous.id,
                            KnowledgePermissionAudit.action == "readers_updated",
                        )
                        .order_by(KnowledgePermissionAudit.created_at, KnowledgePermissionAudit.id)
                        .limit(1)
                    )
                    if first_acl_change is not None:
                        original_restriction = bool(first_acl_change["restricted_before"])
                if readers is not None:
                    if first_acl_change is None:
                        original_readers = set(
                            await session.scalars(
                                select(KnowledgeDocumentGrant.user_id).where(
                                    KnowledgeDocumentGrant.document_id == previous.id,
                                    KnowledgeDocumentGrant.workspace_id == scope.workspace_id,
                                )
                            )
                        )
                    else:
                        original_readers = {UUID(user) for user in first_acl_change["previous_readers"]}
                    if users != original_readers:
                        raise ApplicationError("DOCUMENT_UPLOAD_CONFLICT", "上传标识已用于其他授权范围", 409)
                if (
                    previous.sha256 != digest
                    or previous.name != filename
                    or previous.version_root_id != root_id
                    or previous.change_summary != change_summary
                    or original_restriction != inherited_restriction
                    or previous.enforce_edit_baseline != enforce_expected_current
                    or previous.edit_baseline_id != expected_current_id
                    or previous.editor_user_ids != sorted({str(user) for user in editor_user_ids})
                    or previous.folder_id != folder_id
                ):
                    raise ApplicationError("DOCUMENT_UPLOAD_CONFLICT", "上传标识已用于其他文件", 409)
                await self._require_document_read(session, scope, kb, previous)
                if previous.status != "uploading" and previous.error_code != "KNOWLEDGE_OBJECT_WRITE_FAILED":
                    return self._document_view(previous)
                doc = previous
            else:
                if enforce_expected_current and root_id is not None:
                    current_id = await session.scalar(
                        select(KnowledgeDocument.id).where(
                            KnowledgeDocument.kb_id == kb.id,
                            KnowledgeDocument.workspace_id == scope.workspace_id,
                            KnowledgeDocument.is_current.is_(True),
                            or_(KnowledgeDocument.id == root_id, KnowledgeDocument.version_root_id == root_id),
                        )
                    )
                    if current_id != expected_current_id:
                        raise ApplicationError("DOCUMENT_VERSION_CONFLICT", "现行版本已更新，请重新修订", 409)
                doc = KnowledgeDocument(
                    restricted=inherited_restriction,
                    kb_id=kb.id,
                    folder_id=folder_id,
                    workspace_id=scope.workspace_id,
                    uploaded_by_user_id=scope.user_id,
                    name=filename,
                    mime=content_type or "application/octet-stream",
                    size=len(content),
                    sha256=digest,
                    status="uploading",
                    parse_config=config,
                    native_config_snapshot=await self._native_config_snapshot(kb) if is_native else None,
                    version_root_id=root_id,
                    version_number=version_number,
                    is_current=root_id is None and not kb.control_kind,
                    change_summary=change_summary,
                    upload_idempotency_key=idempotency_key if is_native else None,
                    enforce_edit_baseline=enforce_expected_current,
                    edit_baseline_id=expected_current_id,
                    editor_user_ids=sorted({str(user) for user in editor_user_ids}),
                )
                session.add(doc)
                await session.flush()
            document_id = doc.id
            object_key = f"ws/{scope.workspace_id}/kb/{kb_id}/doc/{doc.id}/original" if is_native else None
            doc.object_key = object_key
            if previous is None:
                session.add_all(
                    [
                        KnowledgeDocumentGrant(document_id=document_id, user_id=user, workspace_id=scope.workspace_id)
                        for user in sorted(users)
                    ]
                )
                if kb.migration_phase is not None:
                    record_change(
                        session,
                        kb,
                        "document_registered",
                        {
                            **document_snapshot(doc),
                            "initial_readers": [str(user) for user in sorted(users)],
                        },
                        document_id,
                    )
        if object_key is not None:
            try:
                await self._native_service().objects.put(object_key, content, content_type, digest)
            except KnowledgeObjectError as exc:
                await self._set_native_upload_status(document_id, False)
                raise ApplicationError("KNOWLEDGE_OBJECT_WRITE_FAILED", "无法保存原件", 502) from exc
            await self._set_native_upload_status(document_id, True)
            return await self.get_document(scope, document_id)
        if dataset_id is None:
            raise ApplicationError("KNOWLEDGE_NOT_READY", "知识库尚未就绪", 409)
        try:
            uploaded = await self.client.upload_document(dataset_id, filename, content, content_type)
            await self._doc_update(
                document_id,
                ragflow_document_id=uploaded.document_id,
                status="uploaded",
            )
            effective = ParserSettings.from_config(config).merged_into(uploaded.parser_config or config)
            await self.client.patch_document_parser(
                dataset_id,
                uploaded.document_id,
                parser_id,
                parse_type,
                effective,
            )
            await self._doc_update(document_id, status="configuring", parse_config=effective)
            await self.client.parse_documents(dataset_id, [uploaded.document_id])
            await self._doc_update(document_id, status="parsing")
        except ApplicationError as exc:
            await self._doc_update(document_id, status="failed", error_code=exc.code)
            raise
        except Exception as exc:
            await self._doc_update(document_id, status="failed", error_code="KNOWLEDGE_UPLOAD_FAILED")
            logger.error(
                "knowledge_upload_failed",
                extra={"document_id": str(document_id), "error_type": type(exc).__name__},
            )
            raise ApplicationError("KNOWLEDGE_UPLOAD_FAILED", "文档上传失败，请重试", 502) from exc
        return await self.get_document(scope, document_id)

    async def list_documents(self, scope: ResourceScope, kb_id: UUID) -> list[KnowledgeDocumentView]:
        """读取本地文档并尽力同步 RAGFlow 解析状态。

        Args:
            scope: 可信用户和空间。
            kb_id: 知识库标识。

        Returns:
            文档列表。
        """
        await self._refresh_document_status(scope, kb_id)
        async with self.factory() as session:
            await self._role(session, scope)
            self._require_read(await self._kb(session, scope, kb_id), scope)
            rows = await session.scalars(
                select(KnowledgeDocument)
                .where(*self._document_list_filters(scope, kb_id))
                .order_by(KnowledgeDocument.created_at.desc(), KnowledgeDocument.id.desc())
            )
            return [self._document_view(row) for row in rows]

    def _document_list_filters(self, scope: ResourceScope, kb_id: UUID) -> tuple[ColumnElement[bool], ...]:
        """统一列表、计数和筛选项的可见性边界。"""
        return (
            KnowledgeDocument.kb_id == kb_id,
            KnowledgeDocument.workspace_id == scope.workspace_id,
            KnowledgeDocument.status.not_in(("deleting", "delete_failed")),
            KnowledgeDocument.is_current.is_(True),
            self.document_readable(scope),
        )

    async def list_document_page(
        self,
        scope: ResourceScope,
        kb_id: UUID,
        q: str,
        file_type: str,
        status: str,
        offset: int,
        limit: int,
        refresh: bool,
    ) -> KnowledgeDocumentPage:
        """在数据库按已授权的当前文档搜索、统计与分页。"""
        if refresh:
            await self._refresh_document_status(scope, kb_id)
        async with self.factory() as session:
            await self._role(session, scope)
            self._require_read(await self._kb(session, scope, kb_id), scope)
            visible = self._document_list_filters(scope, kb_id)
            extension = func.coalesce(func.upper(func.substring(KnowledgeDocument.name, r"^.+[.]([^.]+)$")), "其他")
            pending = or_(
                KnowledgeDocument.status.in_(("uploading", "uploaded", "configuring", "parsing")),
                KnowledgeDocument.preview_status == "pending",
            ).is_(True)
            facets = (
                await session.execute(select(extension, KnowledgeDocument.status, pending).where(*visible).distinct())
            ).all()
            filters = list(visible)
            if query := q.strip():
                filters.append(KnowledgeDocument.name.icontains(query, autoescape=True))
            if file_type:
                filters.append(extension == file_type.upper())
            if status:
                filters.append(KnowledgeDocument.status == status)
            total = await session.scalar(select(func.count()).select_from(KnowledgeDocument).where(*filters))
            rows = await session.scalars(
                select(KnowledgeDocument)
                .where(*filters)
                .order_by(KnowledgeDocument.updated_at.desc(), KnowledgeDocument.name, KnowledgeDocument.id)
                .offset(offset)
                .limit(limit)
            )
            return KnowledgeDocumentPage(
                items=[self._document_view(row) for row in rows],
                total=total or 0,
                file_types=sorted({file_type for file_type, _, _ in facets}),
                statuses=sorted({status for _, status, _ in facets}),
                has_pending=any(is_pending for _, _, is_pending in facets),
            )

    async def _refresh_document_status(self, scope: ResourceScope, kb_id: UUID) -> None:
        """仅在仍由 RAGFlow 管理的库上同步上游解析状态。"""
        async with self.factory() as session:
            await self._role(session, scope)
            kb = await self._kb(session, scope, kb_id)
            self._require_read(kb, scope)
            if kb.backend != "ragflow":
                return
            has_restricted_docs = await session.scalar(
                select(KnowledgeDocument.id)
                .where(
                    KnowledgeDocument.kb_id == kb_id,
                    KnowledgeDocument.restricted.is_(True),
                    self.document_readable(scope),
                )
                .limit(1)
            )
            dataset_ids = (kb.ragflow_dataset_id, kb.restricted_dataset_id if has_restricted_docs else None)
        try:
            # 为共享库、受限库和分页同步设置整体上限，避免串行上游调用耗尽浏览器等待时间。
            async with asyncio.timeout(STATUS_REFRESH_TIMEOUT_SECONDS):
                for dataset_id in filter(None, dataset_ids):
                    try:
                        remote = await self.client.list_documents(dataset_id)
                        await self._sync_documents(scope, kb_id, remote)
                    except ApplicationError:
                        logger.warning("knowledge_status_refresh_failed", extra={"kb_id": str(kb_id)})
        except TimeoutError:
            # 上游缓慢时仍展示本地文档；下一次刷新重新核对状态，不把列表误判为空。
            logger.warning("knowledge_status_refresh_timeout", extra={"kb_id": str(kb_id)})

    async def _set_native_upload_status(self, document_id: UUID, saved: bool) -> None:
        """同一请求并发重试时，迟到的写入结果不能覆盖入队或已发布状态。"""
        async with self.factory.begin() as session:
            await complete_native_upload(session, document_id, saved)

    async def upload_version(
        self,
        scope: ResourceScope,
        document_id: UUID,
        filename: str,
        content: bytes,
        content_type: str,
        change_summary: str,
        idempotency_key: str | None,
    ) -> KnowledgeDocumentView:
        """为同一逻辑文档保存一份独立草稿原件。"""
        async with self.factory() as session:
            doc = await self._document(session, scope, document_id)
            kb_id = doc.kb_id
        return await self.upload(
            scope,
            kb_id,
            filename,
            content,
            content_type,
            version_of=document_id,
            change_summary=change_summary,
            idempotency_key=idempotency_key,
        )

    async def versions(self, scope: ResourceScope, document_id: UUID) -> list[KnowledgeDocumentVersionView]:
        """列出可读历史，草稿仅授予具备管理权和内容读取权的人。"""
        async with self.factory() as session:
            role = await self._role(session, scope)
            doc = await self._document(session, scope, document_id)
            kb = await self._kb(session, scope, doc.kb_id)
            await self._require_document_read(session, scope, kb, doc)
            root_id = doc.version_root_id or doc.id
            query = (
                select(KnowledgeDocument, User.display_name)
                .join(User, User.id == KnowledgeDocument.uploaded_by_user_id)
                .where(
                    KnowledgeDocument.kb_id == kb.id,
                    KnowledgeDocument.workspace_id == scope.workspace_id,
                    or_(KnowledgeDocument.id == root_id, KnowledgeDocument.version_root_id == root_id),
                    KnowledgeDocument.status != "deleting",
                    self.document_readable(scope),
                )
            )
            actions = await library_actions(session, kb, scope.user_id, role)
            if kb.control_kind:
                query = query.where(self.controlled_version_visible(scope, actions))
            elif "manage" not in actions:
                query = query.where(or_(KnowledgeDocument.id == root_id, KnowledgeDocument.published_at.is_not(None)))
            docs = await session.execute(query.order_by(KnowledgeDocument.version_number.desc()))
            return [
                KnowledgeDocumentVersionView(**self._document_view(item).model_dump(), uploaded_by_name=author)
                for item, author in docs
            ]

    async def activate_version(
        self,
        scope: ResourceScope,
        document_id: UUID,
        expected_current_id: UUID,
    ) -> KnowledgeDocumentView:
        """在库行锁与预期版本检查下原子发布或回退。"""
        async with self.factory.begin() as session:
            role = await self._role(session, scope)
            doc = await self._document(session, scope, document_id)
            kb = await self._kb(session, scope, doc.kb_id, lock=True)
            self._require_manage(kb, scope, role)
            self._require_content_write(kb)
            await session.refresh(doc)
            await self._require_document_read(session, scope, kb, doc)
            if kb.backend != "native" or doc.active_run_id is None:
                raise ApplicationError("DOCUMENT_VERSION_NOT_READY", "索引完成后才能发布", 409)
            root_id = doc.version_root_id or doc.id
            current = await session.scalar(
                select(KnowledgeDocument).where(
                    KnowledgeDocument.kb_id == kb.id,
                    KnowledgeDocument.workspace_id == scope.workspace_id,
                    KnowledgeDocument.is_current.is_(True),
                    or_(KnowledgeDocument.id == root_id, KnowledgeDocument.version_root_id == root_id),
                )
            )
            if current is None or current.id != expected_current_id:
                raise ApplicationError("DOCUMENT_VERSION_CONFLICT", "当前版本已更新，请刷新后重试", 409)
            if current.id != doc.id:
                current.is_current = False
                # 先清除旧指针，避免部分唯一索引拒绝同一事务内的新指针。
                await session.flush()
                doc.is_current = True
                doc.published_at = doc.published_at or datetime.now(UTC)
                kb.updated_at = datetime.now(UTC)
                record_change(
                    session,
                    kb,
                    "version_activated",
                    {
                        "root_id": str(root_id),
                        "previous_id": str(current.id),
                        "published_at": doc.published_at.isoformat(),
                    },
                    doc.id,
                )
            return self._document_view(doc)

    async def version_diff(self, scope: ResourceScope, document_id: UUID, against: UUID) -> KnowledgeVersionDiff:
        """验证同一版本链及两端权限，再从两个版本原件计算差异。"""
        async with self.factory() as session:
            await self._role(session, scope)
            before = await self._document(session, scope, against)
            after = await self._document(session, scope, document_id)
            if before.kb_id != after.kb_id or (before.version_root_id or before.id) != (
                after.version_root_id or after.id
            ):
                raise ApplicationError("DOCUMENT_NOT_FOUND", "文档版本不存在", 404)
            kb = await self._kb(session, scope, after.kb_id)
            for item in (before, after):
                await self._require_document_read(session, scope, kb, item)
        return await compare_document_versions(self, scope, before.id, after.id)

    async def get_document(self, scope: ResourceScope, document_id: UUID) -> KnowledgeDocumentView:
        """读取单文档公开状态。

        Args:
            scope: 可信用户和空间。
            document_id: 文档标识。

        Returns:
            文档公开视图。
        """
        async with self.factory() as session:
            await self._role(session, scope)
            doc = await self._document(session, scope, document_id)
            kb = await self._kb(session, scope, doc.kb_id)
            await self._require_document_read(session, scope, kb, doc)
            return self._document_view(doc)

    async def operation_status(
        self, scope: ResourceScope, document_id: UUID, operation_id: UUID,
    ) -> DocumentOperationView:
        """先读已提交回执，再读取有权查看的当前版本，避免返回提交前的旧解析状态。"""
        async with self.factory() as session:
            receipt = await session.get(
                KnowledgeDocumentOperation, (document_id, scope.workspace_id, scope.user_id, operation_id),
            )
            doc = await self._document(session, scope, document_id)
            kb = await self._kb(session, scope, doc.kb_id)
            await self._require_document_read(session, scope, kb, doc)
            if receipt is None:
                return DocumentOperationView()
            return DocumentOperationView(
                operation=receipt.operation,
                write_request_id=receipt.write_request_id,
                document=self._document_view(doc) if receipt.operation == "parse" else None,
            )

    async def parse(
        self, scope: ResourceScope, document_id: UUID, parser_settings: ParserSettings | None,
        *, basic_once: bool = False, idempotency_key: UUID | None = None,
    ) -> KnowledgeDocumentView:
        """重新写配置并触发解析；失败保留可重试状态。

        Args:
            scope: 可信用户和空间。
            document_id: 文档标识。
            parser_settings: 可选本次解析覆盖。
            basic_once: 本次只使用原生解析和本地 OCR。
            idempotency_key: 同一操作的重试编号。

        Returns:
            文档公开视图。
        """
        failure: ApplicationError | None = None
        async with self.factory.begin() as session:
            doc = await self._document(session, scope, document_id)
            kb = await self._kb(session, scope, doc.kb_id, lock=True)
            await self.require_library_action(session, scope, kb, "manage")
            self._require_content_write(kb, controlled_draft=True)
            await self._require_document_read(session, scope, kb, doc)
            if basic_once and kb.backend != "native":
                raise ApplicationError("NATIVE_REQUIRED", "仅原生知识库支持单次基础解析", 422)
            write = DocumentWrite(scope, document_id, idempotency_key, "parse", {
                "basic_once": basic_once,
                "parser_settings": parser_settings.model_dump(mode="json") if parser_settings else None,
            })
            if await write.replayed(session):
                # 等待库行锁时，原请求可能已入队，甚至已被后台完成。
                await session.refresh(doc)
                return self._document_view(doc)
            if kb.backend == "native":
                self._native_service()
                queued = await session.get(KnowledgeDocument, document_id, with_for_update=True, populate_existing=True)
                if queued is None or queued.object_key is None or queued.status in {"uploading", "deleting"}:
                    raise ApplicationError("DOCUMENT_NOT_READY", "文档尚未上传完成", 409)
                if kb.control_kind and queued.status not in {"failed", "ready", "uploaded", "parsing"}:
                    raise ApplicationError("DOCUMENT_CONTROL_RETRY_NOT_NEEDED", "当前文档无需重新解析", 409)
                if kb.control_kind and queued.error_code == "KNOWLEDGE_OBJECT_WRITE_FAILED":
                    raise ApplicationError("DOCUMENT_CONTROL_UPLOAD_RETRY", "原件保存失败，请重试上传", 409)
                if queued.status not in {"uploaded", "parsing"}:
                    # 人工重新解析采用最新库策略；仅本次基础解析保留原分块参数。
                    if not basic_once or queued.status != "failed" or not queued.native_config_snapshot:
                        queued.native_config_snapshot = await self._native_config_snapshot(kb)
                    if basic_once:
                        queued.native_config_snapshot = DocumentParseInput.basic_snapshot(queued.native_config_snapshot)
                    queued.status = "uploaded"
                    queued.index_attempt = 0
                    queued.pending_run_id = None
                    queued.index_lease_until = None
                    queued.progress = 0
                    queued.error_code = None
                    queued.error_message = None
                    queued.updated_at = datetime.now(UTC)
                    if queued.preview_status == "failed":
                        queued.preview_status = None
                write.record(session)
                return self._document_view(queued)
            dataset_id = self._dataset_for(kb, doc)
            if not dataset_id or not doc.ragflow_document_id:
                raise ApplicationError("DOCUMENT_NOT_READY", "文档尚未上传完成", 409)
            remote_document_id = doc.ragflow_document_id
            parser_id = kb.parser_id
            parse_type = kb.parse_type
            # 重新解析默认使用知识库当前配置；显式覆盖只影响本次文档。
            base = parser_settings.merged_into(kb.parser_config) if parser_settings else kb.parser_config
            try:
                await self.client.patch_document_parser(dataset_id, remote_document_id, parser_id, parse_type, base)
                if doc.parse_config != base:
                    doc.parse_config = base
                    record_change(session, kb, "document_configured", {"parse_config": base}, doc.id)
                await self.client.parse_documents(dataset_id, [remote_document_id])
                doc.status, doc.parse_config, doc.progress = "parsing", base, 0.0
                doc.error_code, doc.error_message = None, None
                write.record(session)
            except ApplicationError as exc:
                doc.status, doc.error_code = "failed", exc.code
                failure = exc
            doc.updated_at = datetime.now(UTC)
        if failure:
            raise failure
        return await self.get_document(scope, document_id)

    async def delete_document(self, scope: ResourceScope, document_id: UUID) -> None:
        """删除 RAGFlow 文档，成功后移除本地元数据。

        Args:
            scope: 可信用户和空间。
            document_id: 文档标识。
        """
        failure: ApplicationError | None = None
        async with self.factory.begin() as session:
            role = await self._role(session, scope)
            doc = await self._document(session, scope, document_id)
            kb = await self._kb(session, scope, doc.kb_id, lock=True)
            self._require_manage(kb, scope, role)
            self._require_content_write(kb)
            await session.refresh(doc)
            if kb.backend == "native":
                root_id = doc.version_root_id or doc.id
                if doc.status == "deleting":
                    return
                await session.execute(
                    update(KnowledgeDocument)
                    .where(
                        KnowledgeDocument.kb_id == kb.id,
                        KnowledgeDocument.workspace_id == scope.workspace_id,
                        or_(KnowledgeDocument.id == root_id, KnowledgeDocument.version_root_id == root_id),
                    )
                    .values(
                        status="deleting",
                        pending_run_id=None,
                        index_lease_until=None,
                        updated_at=datetime.now(UTC),
                    )
                )
                record_change(session, kb, "document_deleted", {"root_id": str(root_id)}, doc.id)
                return
            if doc.status in {"uploading", "uploaded", "configuring"}:
                raise ApplicationError("DOCUMENT_NOT_READY", "原件仍在上传，请稍后删除", 409)
            dataset_id = self._dataset_for(kb, doc)
            remote_document_id = doc.ragflow_document_id
            if dataset_id and remote_document_id:
                try:
                    await self.client.delete_documents(dataset_id, [remote_document_id])
                except ApplicationError as exc:
                    doc.status, doc.error_code = "delete_failed", exc.code
                    doc.updated_at = datetime.now(UTC)
                    failure = exc
            if failure is None:
                if kb.migration_phase is not None:
                    record_change(session, kb, "document_deleted", document_snapshot(doc), doc.id)
                await session.delete(doc)
        if failure:
            raise failure

    async def open_document_file(
        self,
        scope: ResourceScope,
        document_id: UUID,
        byte_range: str | None = None,
        *,
        preview: bool = False,
    ) -> DocumentDownload:
        """校验读权限后打开 RAGFlow 原文件流。

        Args:
            scope: 可信用户和空间。
            document_id: 文档标识。

        Returns:
            文档视图与流式文件。

        Raises:
            ApplicationError: 文档不存在、未就绪或原文件超过大小限制。
        """
        async with self.factory() as session:
            await self._role(session, scope)
            doc = await self._document(session, scope, document_id)
            kb = await self._kb(session, scope, doc.kb_id)
            await self._require_document_read(session, scope, kb, doc)
            if doc.status == "deleting" or kb.status == "deleting":
                raise ApplicationError("DOCUMENT_NOT_FOUND", "文档不存在", 404)
            if preview and (kb.backend != "native" or doc.preview_key is None):
                raise ApplicationError("DOCUMENT_PREVIEW_NOT_READY", "文档预览暂不可用", 404)
            object_key = doc.preview_key if preview else doc.object_key
            dataset_id = self._dataset_for(kb, doc)
            if not object_key and (not dataset_id or not doc.ragflow_document_id):
                raise ApplicationError("DOCUMENT_NOT_READY", "文档尚未上传完成", 409)
            remote_document_id = doc.ragflow_document_id
            view = self._document_view(doc)
            if preview:
                view = view.model_copy(update={"mime": "application/pdf", "name": f"{doc.name}.pdf"})
        if object_key:
            try:
                read = await self._native_service().objects.open(object_key, byte_range)
            except KnowledgeObjectRangeError:
                raise
            except KnowledgeObjectNotFound as exc:
                raise ApplicationError("DOCUMENT_FILE_NOT_FOUND", "原件不存在", 404) from exc
            except KnowledgeObjectError as exc:
                raise ApplicationError("KNOWLEDGE_OBJECT_UNAVAILABLE", "暂时无法读取原件", 502) from exc
            return DocumentDownload(
                view,
                read,
                status_code=read.status_code,
                content_range=read.content_range,
                supports_ranges=True,
            )
        assert dataset_id is not None and remote_document_id is not None
        file = await self.client.download_document(dataset_id, remote_document_id)
        if file.content_length is not None and file.content_length > self.settings.knowledge_max_file_bytes:
            await file.aclose()
            raise ApplicationError("KNOWLEDGE_FILE_TOO_LARGE", "文件超过允许大小", 413)
        return DocumentDownload(view=view, file=file)

    async def preview_page_count(self, scope: ResourceScope, document_id: UUID) -> int | None:
        """按原件鉴权读取已生成的预览件，页数不可读时保留并排预览能力。"""
        try:
            download = await self.open_document_file(scope, document_id, preview=True)
        except ApplicationError as exc:
            if exc.code == "DOCUMENT_PREVIEW_NOT_READY":
                return None
            raise
        file = download.file
        assert isinstance(file, KnowledgeObjectRead)
        try:
            if file.content_length > MAX_PREVIEW_BYTES:
                return None
            data = bytearray()
            async for block in file.stream():
                if len(data) + len(block) > MAX_PREVIEW_BYTES:
                    return None
                data.extend(block)
        except KnowledgeObjectError:
            return None
        finally:
            await file.close()
        return await asyncio.to_thread(rendered_pdf_page_count, bytes(data))

    async def chunk_figure(self, scope: ResourceScope, document_id: UUID, run_id: UUID, ordinal: int) -> bytes:
        """每次展开图片都复核文档权限和索引批次，避免换版后展示旧图。"""
        async with self.factory() as session:
            await self._role(session, scope)
            doc = await self._document(session, scope, document_id)
            kb = await self._kb(session, scope, doc.kb_id)
            await self._require_document_read(session, scope, kb, doc)
            if kb.backend != "native" or doc.active_run_id != run_id or "deleting" in (doc.status, kb.status):
                raise ApplicationError("KNOWLEDGE_FIGURE_NOT_FOUND", "图片已失效", 404)
            encoded = await session.scalar(
                select(KnowledgeIndexedChunk.positions[0]["figure_jpeg"].as_string()).where(
                    KnowledgeIndexedChunk.document_id == document_id,
                    KnowledgeIndexedChunk.workspace_id == scope.workspace_id,
                    KnowledgeIndexedChunk.run_id == run_id,
                    KnowledgeIndexedChunk.ordinal == ordinal,
                )
            )
            if not encoded:
                raise ApplicationError("KNOWLEDGE_FIGURE_NOT_FOUND", "该块没有图片", 404)
            return base64.b64decode(encoded, validate=True)

    async def list_document_chunks(
        self,
        scope: ResourceScope,
        document_id: UUID,
        offset: int,
        limit: int,
        *,
        index_run_id: UUID | None = None,
    ) -> KnowledgeChunkPage:
        """读取文档分块只读列表。

        Args:
            scope: 可信用户和空间。
            document_id: 文档标识。
            offset: 起始偏移。
            limit: 每页条数。
            index_run_id: 分页时客户端已读的索引批次。

        Returns:
            分块分页结果。
        """
        if offset < 0 or limit < 1:
            raise ApplicationError("INVALID_PAGINATION", "分页参数不正确", 422)
        async with self.factory() as session:
            await self._role(session, scope)
            doc = await self._document(session, scope, document_id)
            kb = await self._kb(session, scope, doc.kb_id)
            await self._require_document_read(session, scope, kb, doc)
            if kb.backend == "native":
                if index_run_id is not None and index_run_id != doc.active_run_id:
                    raise ApplicationError("KNOWLEDGE_CHUNK_RUN_CHANGED", "分块索引已更新，请从第一页查看", 409)
                query = select(KnowledgeIndexedChunk).where(
                    KnowledgeIndexedChunk.document_id == doc.id,
                    KnowledgeIndexedChunk.workspace_id == scope.workspace_id,
                    KnowledgeIndexedChunk.run_id == doc.active_run_id,
                )
                chunks = await session.scalars(
                    query.order_by(KnowledgeIndexedChunk.ordinal).offset(offset).limit(limit)
                )
                run = await session.get(KnowledgeIndexRun, doc.active_run_id) if doc.active_run_id else None
                return KnowledgeChunkPage(
                    total=doc.chunk_count if doc.active_run_id else 0,
                    offset=offset,
                    limit=limit,
                    version_number=doc.version_number,
                    index_run_id=doc.active_run_id,
                    strategy=native_chunk_strategy(
                        doc.name,
                        (run.max_chunk_characters if run else 512),
                        (run.overlap_characters if run else 64),
                        parent_characters=(
                            run.details.get("parent_characters")
                            if run and run.details and run.details.get("structure_enabled") else None
                        ),
                    ),
                    chunks=[
                        KnowledgeChunkItem(
                            content=chunk.content,
                            reading_content=reading_override(chunk.content, chunk.positions),
                            ordinal=chunk.ordinal,
                            char_count=len(chunk.content),
                            positions=retrieval_positions(chunk.positions),
                        )
                        for chunk in chunks
                    ],
                )
            dataset_id = self._dataset_for(kb, doc)
            if not dataset_id or not doc.ragflow_document_id:
                raise ApplicationError("DOCUMENT_NOT_READY", "文档尚未上传完成", 409)
            remote_document_id = doc.ragflow_document_id
        page = offset // limit + 1
        result = await self.client.list_chunks(dataset_id, remote_document_id, page, limit)
        return KnowledgeChunkPage(
            total=result.total,
            offset=offset,
            limit=limit,
            chunks=[
                KnowledgeChunkItem(content=item.content, available=item.available, positions=item.positions)
                for item in result.chunks
            ],
        )

    async def search_test(
        self,
        scope: ResourceScope,
        kb_id: UUID,
        args: RetrievalTestInput,
        *,
        shadow: bool = False,
    ) -> RetrievalTestResult:
        """手工检索和题集评测使用与问答相同的授权检索流程。"""
        async with self.factory() as session:
            await self._role(session, scope)
            kb = await self._kb(session, scope, kb_id)
            self._require_read(kb, scope)
            if kb.control_kind:
                await self.require_library_action(session, scope, kb, "manage")
            if kb.status != "ready" or not (kb.backend == "native" or kb.ragflow_dataset_id):
                raise ApplicationError("KNOWLEDGE_NOT_READY", "知识库尚未就绪", 409)
            if shadow and (kb.backend != "ragflow" or kb.migration_phase != "staging"):
                raise ApplicationError("KNOWLEDGE_MIGRATION_STATE", "此知识库没有可查询的影子索引", 409)
        top_k = min(args.top_k, self.settings.knowledge_test_top_k)
        if shadow:
            chunks = await self._native_service().search(
                scope,
                [kb],
                args.query,
                top_k,
                args.threshold,
                self.document_readable(scope),
                self._role,
                shadow=True,
            )
        elif kb.control_kind:
            chunks = (await self.retrieve(
                scope, KnowledgeSearchArgs(query=args.query, kb_ids=[kb_id]), controlled=True,
                test_options=(top_k, args.threshold),
            )).chunks
        else:
            chunks = await self._scoped_retrieval(
                scope, [kb], args.query, top_k, args.threshold, native_threshold=args.threshold,
            )
        result = [
            RetrievalTestChunk(
                content=chunk.content[:RETRIEVAL_TEST_CHUNK_CHARACTERS],
                document_id=chunk.document_id,
                document_name=chunk.document_name,
                similarity=chunk.similarity,
                positions=chunk.positions,
                version_number=chunk.version_number,
            )
            for chunk in chunks
        ]
        return RetrievalTestResult(effective_top_k=top_k, chunks=result)

    async def reparse_all(self, scope: ResourceScope, kb_id: UUID) -> list[KnowledgeDocumentView]:
        """把知识库当前配置批量应用到已有文档并触发重新解析。

        Args:
            scope: 可信用户和空间。
            kb_id: 知识库标识。

        Returns:
            刷新后的文档列表。
        """
        failure: ApplicationError | None = None
        async with self.factory.begin() as session:
            kb = await self._kb(session, scope, kb_id, lock=True)
            await self.require_library_action(session, scope, kb, "manage")
            self._require_content_write(kb, controlled_draft=True)
            if kb.backend == "native":
                self._native_service()
                await session.execute(
                    update(KnowledgeDocument)
                    .where(
                        KnowledgeDocument.kb_id == kb.id,
                        KnowledgeDocument.workspace_id == scope.workspace_id,
                        KnowledgeDocument.object_key.is_not(None),
                        KnowledgeDocument.status.in_(("ready", "failed")),
                        KnowledgeDocument.is_current.is_(True),
                        or_(
                            KnowledgeDocument.error_code.is_(None),
                            KnowledgeDocument.error_code != "KNOWLEDGE_OBJECT_WRITE_FAILED",
                        ),
                        self.document_readable(scope),
                    )
                    .values(
                        status="uploaded",
                        native_config_snapshot=await self._native_config_snapshot(kb),
                        index_attempt=0,
                        pending_run_id=None,
                        index_lease_until=None,
                        progress=0,
                        error_code=None,
                        error_message=None,
                        updated_at=datetime.now(UTC),
                    )
                )
                native_rows = await session.scalars(
                    select(KnowledgeDocument)
                    .where(
                        KnowledgeDocument.kb_id == kb.id,
                        KnowledgeDocument.workspace_id == scope.workspace_id,
                        KnowledgeDocument.status != "deleting",
                        KnowledgeDocument.is_current.is_(True),
                        self.document_readable(scope),
                    )
                    .order_by(KnowledgeDocument.created_at.desc(), KnowledgeDocument.id.desc())
                )
                return [self._document_view(row) for row in native_rows]
            if kb.status != "ready" or not kb.ragflow_dataset_id:
                raise ApplicationError("KNOWLEDGE_NOT_READY", "知识库尚未就绪", 409)
            parser_config = dict(kb.parser_config or {})
            rows = (
                await session.scalars(
                    select(KnowledgeDocument).where(
                        KnowledgeDocument.kb_id == kb_id,
                        KnowledgeDocument.workspace_id == scope.workspace_id,
                        KnowledgeDocument.ragflow_document_id.is_not(None),
                    )
                )
            ).all()
            groups: dict[str, list[tuple[UUID, str]]] = {}
            for doc in rows:
                dataset_id = self._dataset_for(kb, doc)
                if dataset_id and doc.ragflow_document_id:
                    groups.setdefault(dataset_id, []).append((doc.id, doc.ragflow_document_id))
            for dataset_id, pairs in groups.items():
                failure = await self._reparse_dataset(session, kb, dataset_id, pairs, parser_config)
                if failure is not None:
                    break
        if failure is not None:
            raise failure
        return await self.list_documents(scope, kb_id)

    async def _reparse_dataset(
        self,
        session: AsyncSession,
        kb: KnowledgeBase,
        dataset_id: str,
        pairs: list[tuple[UUID, str]],
        parser_config: dict[str, object],
    ) -> ApplicationError | None:
        """批量应用配置，解析失败也要保留已同步的数据库状态与变更日志。"""
        document_ids = [item[0] for item in pairs]
        remote_ids = [item[1] for item in pairs]
        statement = update(KnowledgeDocument).where(KnowledgeDocument.id.in_(document_ids))
        now = datetime.now(UTC)
        try:
            await self.client.apply_dataset_parser_config(dataset_id)
            await session.execute(
                statement.values(
                    parse_config=parser_config,
                    parse_config_version=KnowledgeDocument.parse_config_version + 1,
                    status="configuring",
                    error_code=None,
                    error_message=None,
                    progress=0.0,
                    updated_at=now,
                )
            )
            if kb.migration_phase is not None:
                record_change(
                    session,
                    kb,
                    "documents_configured",
                    {
                        "document_ids": [str(doc_id) for doc_id in document_ids],
                        "parse_config": parser_config,
                    },
                )
            for start in range(0, len(remote_ids), REPARSE_BATCH_SIZE):
                await self.client.parse_documents(dataset_id, remote_ids[start : start + REPARSE_BATCH_SIZE])
            await session.execute(statement.values(status="parsing", updated_at=now))
        except ApplicationError as exc:
            await session.execute(statement.values(status="failed", error_code=exc.code, updated_at=now))
            return exc
        return None

    async def _scoped_retrieval(
        self,
        scope: ResourceScope,
        bases: list[KnowledgeBase],
        query: str,
        top_k: int,
        threshold: float,
        *,
        native_threshold: float | None = None,
    ) -> list[KnowledgeChunk]:
        """共享资料按库召回，受限资料按授权文档召回，再复核两类来源。"""
        native_bases = [kb for kb in bases if kb.backend == "native" and kb.migration_phase != REPLAY_LEGACY_PHASE]
        legacy_bases = [kb for kb in bases if kb.backend != "native"]
        replay_bases = [kb.id for kb in bases if kb.migration_phase == REPLAY_LEGACY_PHASE]
        minimum_score = (
            self.settings.knowledge_native_similarity_threshold if native_threshold is None else native_threshold
        )
        native = (
            await self._native_service().search(
                scope,
                native_bases,
                query,
                top_k,
                minimum_score,
                self.document_readable(scope),
                self._role,
            )
            if native_bases
            else []
        )
        legacy = await self._ragflow_retrieval(scope, legacy_bases, query, top_k, threshold)
        replayed = await self._replayed_retrieval(scope, replay_bases, query, top_k, threshold) if replay_bases else []
        # 两个引擎的分数口径不同，混合过渡按各自排名交错。
        return [hit for group in zip_longest(native, legacy, replayed) for hit in group if hit is not None][:top_k]

    async def _replayed_retrieval(
        self,
        scope: ResourceScope,
        base_ids: list[UUID],
        query: str,
        top_k: int,
        threshold: float,
    ) -> list[KnowledgeChunk]:
        """查询已激活的回放映射，使用最新应用权限和文档版本。"""
        library_filters = (
            KnowledgeBase.id.in_(base_ids),
            KnowledgeBase.workspace_id == scope.workspace_id,
            KnowledgeBase.backend == "native",
            KnowledgeBase.migration_phase == REPLAY_LEGACY_PHASE,
            KnowledgeBase.status == "ready",
            library_visible(scope.user_id),
        )
        doc_statement = (
            select(KnowledgeDocument)
            .join(
                KnowledgeBase,
                KnowledgeBase.id == KnowledgeDocument.kb_id,
            )
            .where(
                *library_filters,
                KnowledgeDocument.workspace_id == scope.workspace_id,
                KnowledgeDocument.is_current.is_(True),
                KnowledgeDocument.status.not_in(("deleting", "delete_failed")),
                self.document_readable(scope),
            )
        )
        target_rows = select(KnowledgeBase.id, KnowledgeBase.replay_target).where(*library_filters)
        grouped: dict[str, dict[str, UUID]] = {}
        async with self.factory() as session:
            await self._role(session, scope)
            snapshots = dict((await session.execute(target_rows)).tuples().all())
            targets = {kb_id: ReplayTarget.model_validate(snapshot) for kb_id, snapshot in snapshots.items()}
            allowed_docs = await session.execute(
                doc_statement.where(KnowledgeBase.id.in_(targets)).with_only_columns(
                    KnowledgeDocument.id,
                    KnowledgeDocument.kb_id,
                    KnowledgeDocument.restricted,
                )
            )
            for doc_id, kb_id, restricted in allowed_docs:
                target = targets[kb_id]
                dataset = target.restricted_dataset_id if restricted else target.shared_dataset_id
                remote_id = target.documents.get(doc_id)
                if dataset and remote_id:
                    grouped.setdefault(dataset, {})[remote_id] = doc_id
        hits: list[tuple[RetrievedChunk, UUID]] = []
        for dataset_id, route_documents in grouped.items():
            remote_ids = list(route_documents)
            for offset in range(0, len(remote_ids), REPLAY_RETRIEVAL_DOCUMENT_BATCH_SIZE):
                batch = remote_ids[offset : offset + REPLAY_RETRIEVAL_DOCUMENT_BATCH_SIZE]
                allowed = set(batch)
                chunks = await self.client.retrieve([dataset_id], query, top_k, threshold, document_ids=batch)
                hits.extend(
                    (item, route_documents[item.document_id])
                    for item in chunks
                    if item.dataset_id == dataset_id and item.document_id in allowed
                )
        if not hits:
            return []
        async with self.factory() as session:
            await self._role(session, scope)
            authorized_docs = await session.scalars(
                doc_statement.where(
                    KnowledgeDocument.id.in_({doc_id for _, doc_id in hits}),
                    or_(
                        *(
                            and_(KnowledgeBase.id == kb_id, KnowledgeBase.replay_target == snapshot)
                            for kb_id, snapshot in snapshots.items()
                        )
                    ),
                )
            )
            sources = {doc.id: doc for doc in authorized_docs}
        ranked = sorted(
            hits,
            key=lambda pair: pair[0].similarity if pair[0].similarity is not None else -1,
            reverse=True,
        )
        return [
            KnowledgeChunk(
                content=chunk.content,
                kb_id=doc.kb_id,
                document_id=doc.id,
                document_name=doc.name,
                similarity=chunk.similarity,
                positions=chunk.positions,
                version_number=doc.version_number,
            )
            for chunk, source_id in ranked
            if (doc := sources.get(source_id)) is not None
        ][:top_k]

    async def _ragflow_retrieval(
        self, scope: ResourceScope, bases: list[KnowledgeBase], query: str, top_k: int, threshold: float
    ) -> list[KnowledgeChunk]:
        """保留旧库独立路由和上游命中复核。"""
        base_ids = [kb.id for kb in bases]
        shared: dict[str, list[str]] = {}
        restricted: dict[UUID, str] = {}
        for kb in bases:
            if kb.ragflow_dataset_id:
                shared.setdefault(kb.embedding_model, []).append(kb.ragflow_dataset_id)
            if kb.restricted_dataset_id:
                restricted[kb.id] = kb.restricted_dataset_id
        allowed: dict[str, list[str]] = {}
        if restricted:
            async with self.factory() as session:
                rows = (
                    await session.execute(
                        select(KnowledgeDocument.kb_id, KnowledgeDocument.ragflow_document_id).where(
                            KnowledgeDocument.kb_id.in_(restricted),
                            KnowledgeDocument.workspace_id == scope.workspace_id,
                            KnowledgeDocument.restricted.is_(True),
                            KnowledgeDocument.is_current.is_(True),
                            KnowledgeDocument.status.not_in(("deleting", "delete_failed")),
                            KnowledgeDocument.ragflow_document_id.is_not(None),
                            self.document_readable(scope),
                        )
                    )
                ).all()
            for kb_id, remote_id in rows:
                if remote_id:
                    allowed.setdefault(restricted[kb_id], []).append(remote_id)

        retrieved: list[RetrievedChunk] = []
        batches = 0
        for dataset_ids in shared.values():
            for start in range(0, len(dataset_ids), RETRIEVAL_DATASET_BATCH_SIZE):
                batch = dataset_ids[start : start + RETRIEVAL_DATASET_BATCH_SIZE]
                search_result = await self.client.retrieve(batch, query, top_k, threshold)
                retrieved.extend(chunk for chunk in search_result if chunk.dataset_id in batch)
                batches += 1
        for dataset_id, remote_ids in allowed.items():
            search_result = await self.client.retrieve([dataset_id], query, top_k, threshold, document_ids=remote_ids)
            allowed_ids = set(remote_ids)
            retrieved.extend(
                chunk for chunk in search_result if chunk.dataset_id == dataset_id and chunk.document_id in allowed_ids
            )
            batches += 1
        if not retrieved:
            return []
        if batches > 1:
            retrieved.sort(key=lambda chunk: chunk.similarity if chunk.similarity is not None else -1, reverse=True)

        # 网络请求期间可能撤权或切换库可见性。只用最新数据库记录组装来源。
        hit_ids = {chunk.document_id for chunk in retrieved}
        async with self.factory() as session:
            await self._role(session, scope)
            sources = (
                await session.execute(
                    select(KnowledgeDocument, KnowledgeBase)
                    .join(KnowledgeBase, KnowledgeBase.id == KnowledgeDocument.kb_id)
                    .where(
                        KnowledgeDocument.workspace_id == scope.workspace_id,
                        KnowledgeDocument.ragflow_document_id.in_(hit_ids),
                        KnowledgeDocument.is_current.is_(True),
                        KnowledgeDocument.status.not_in(("deleting", "delete_failed")),
                        KnowledgeBase.id.in_(base_ids),
                        KnowledgeBase.workspace_id == scope.workspace_id,
                        KnowledgeBase.backend == "ragflow",
                        KnowledgeBase.status == "ready",
                        library_visible(scope.user_id),
                        self.document_readable(scope),
                    )
                )
            ).all()
            documents = {doc.ragflow_document_id: (doc, kb) for doc, kb in sources}

        result: list[KnowledgeChunk] = []
        seen: set[tuple[str, str, str]] = set()
        for chunk in retrieved:
            source = documents.get(chunk.document_id)
            if source is None:
                continue
            doc, kb = source
            key = (chunk.dataset_id, chunk.document_id, chunk.content)
            if self._dataset_for(kb, doc) != chunk.dataset_id or key in seen:
                continue
            seen.add(key)
            result.append(
                KnowledgeChunk(
                    content=chunk.content,
                    kb_id=kb.id,
                    document_id=doc.id,
                    document_name=doc.name,
                    similarity=chunk.similarity,
                    positions=chunk.positions,
                )
            )
            if len(result) == top_k:
                break
        return result

    async def retrieve(
        self,
        scope: ResourceScope,
        args: KnowledgeSearchArgs,
        *,
        controlled: bool = False,
        test_options: tuple[int, float] | None = None,
    ) -> KnowledgeSearchResult:
        """在用户与 Agent 共同允许的库中搜索，不截断整库候选范围。"""
        # 统一问答可在服务端身份下搜索所有可读受控库；旧的库内入口仍显式限定一个库。
        async with self.factory() as session:
            await self._role(session, scope)
            statement = select(KnowledgeBase).where(
                KnowledgeBase.workspace_id == scope.workspace_id,
                KnowledgeBase.status == "ready",
                KnowledgeBase.control_kind.is_not(None) if controlled else KnowledgeBase.control_kind.is_(None),
                self.library_enabled(self.settings.knowledge_legacy_enabled),
                or_(KnowledgeBase.backend == "native", KnowledgeBase.ragflow_dataset_id.is_not(None)),
                library_visible(scope.user_id),
            )
            if args.kb_ids:
                statement = statement.where(KnowledgeBase.id.in_(args.kb_ids))
            bases = list(await session.scalars(statement.order_by(KnowledgeBase.id)))
        if not bases:
            raise ApplicationError("KNOWLEDGE_ACCESS_DENIED", "没有可用的知识库", 403)
        top_k = min(bases[0].retrieval_top_k if controlled else args.top_k, self.settings.knowledge_top_k)
        threshold = bases[0].retrieval_threshold if controlled else self.settings.knowledge_similarity_threshold
        if test_options:
            top_k, threshold = test_options
        base_profiles = {kb.id: kb.reranker_model_profile_id for kb in bases}
        inherited = [kb.id for kb in bases if (kb.parser_config or {}).get("inherit_reranker")]
        if inherited and self.config_service:
            catalog = await self.config_service.capabilities()
            default = catalog.defaults.get("rerank")
            if default and any(o.id == default and "rerank" in o.roles for o in catalog.options):
                for identifier in inherited:
                    base_profiles[identifier] = UUID(hex=default)
        has_reranker = any(base_profiles.values())
        associate = controlled and top_k > 1 and all(kb.backend == "native" for kb in bases)
        candidate_limit = min(MAX_CROSS_ENCODER_CANDIDATES, max(24, top_k * 4)) if has_reranker else top_k
        if associate:
            candidate_limit = min(MAX_CROSS_ENCODER_CANDIDATES, max(candidate_limit, 12, top_k * 3))
        chunks = await self._scoped_retrieval(
            scope,
            bases,
            args.query,
            candidate_limit,
            threshold,
            native_threshold=threshold if controlled else None,
        )
        if has_reranker and chunks:
            if self.config_service is None:
                raise ApplicationError("KNOWLEDGE_MODEL_PROFILES_UNAVAILABLE", "知识库模型档案服务不可用", 503)
            grouped: dict[UUID | None, list[KnowledgeChunk]] = {}
            for chunk in chunks:
                grouped.setdefault(base_profiles.get(chunk.kb_id), []).append(chunk)
            reranked_groups: list[list[KnowledgeChunk]] = []
            for profile_id, candidates in grouped.items():
                if profile_id is not None:
                    try:
                        model_settings = await self.config_service.settings_for_enterprise_profile(
                            profile_id, base=self.settings,
                            require_available=any(chunk.kb_id in inherited for chunk in candidates),
                        )
                        candidates = await rerank_chunks(model_settings, args.query, candidates)
                    except ApplicationError as exc:
                        # 模型失败不抹去已授权的混合召回。保留可追溯的降级原因。
                        for candidate in candidates:
                            if candidate.positions and isinstance(candidate.positions[0], dict):
                                candidate.positions[0] = {**candidate.positions[0], "rerank_status": "fallback",
                                                          "rerank_error": exc.code}
                reranked_groups.append(candidates)
            chunks = [
                chunk for group in zip_longest(*reranked_groups) for chunk in group if chunk is not None
            ]
        chunks = select_complementary(args.query, chunks, top_k) if associate else chunks[:top_k]
        remaining = self.settings.knowledge_max_context_characters
        result: list[KnowledgeChunk] = []
        for chunk in chunks:
            if remaining <= 0:
                break
            if len(chunk.content) > remaining:
                # 总上下文不足时优先保留真正命中的子块，避免父块开头截断证据和错位引用。
                pos = chunk.positions[0] if chunk.positions else None
                span = pos.get("matched_span") if isinstance(pos, dict) else None
                if (isinstance(pos, dict) and isinstance(span, list) and len(span) == 2
                        and all(type(v) is int for v in span)
                        and 0 <= span[0] < span[1] <= len(chunk.content)):
                    content = chunk.content[span[0]:span[1]][:remaining]
                    position = {**pos, "matched_span": [0, len(content)], "context_count": 1}
                    result.append(chunk.model_copy(update={"content": content, "positions": [position]}))
                else:
                    result.append(chunk.model_copy(update={"content": chunk.content[:remaining]}))
            else:
                result.append(chunk)
            remaining -= len(result[-1].content)
        return KnowledgeSearchResult(chunks=result)

    async def _doc_update(self, document_id: UUID, **values: object) -> None:
        """在一个短事务中更新文档状态。

        Args:
            document_id: 文档标识。
            values: 待更新字段。
        """
        async with self.factory.begin() as session:
            if "ragflow_document_id" in values:
                kb_id = await session.scalar(select(KnowledgeDocument.kb_id).where(KnowledgeDocument.id == document_id))
                if kb_id is None:
                    return
                kb = await session.get(KnowledgeBase, kb_id, with_for_update=True)
                doc = await session.get(KnowledgeDocument, document_id)
                if kb is None or doc is None:
                    return
                for field, value in values.items():
                    setattr(doc, field, value)
                doc.updated_at = datetime.now(UTC)
                if kb.migration_phase is not None:
                    record_change(session, kb, "document_saved", document_snapshot(doc), document_id)
                return
            await session.execute(
                update(KnowledgeDocument)
                .where(KnowledgeDocument.id == document_id)
                .values(**values, updated_at=datetime.now(UTC))
            )

    async def _discard_dataset(self, created: DatasetInfo | None) -> None:
        """创建知识库中途失败时尽力清理已创建的 RAGFlow dataset。

        Args:
            created: 已创建的 dataset；创建本身失败时为空。
        """
        if created is None:
            return
        try:
            await self.client.delete_dataset(created.dataset_id)
        except ApplicationError:
            logger.warning("knowledge_cleanup_failed", extra={"dataset_id": created.dataset_id})

    async def _kb_failed(self, kb_id: UUID, code: str) -> None:
        """创建失败时保留可诊断状态，不删除用户刚建立的记录。

        Args:
            kb_id: 知识库标识。
            code: 稳定错误码。
        """
        async with self.factory.begin() as session:
            await session.execute(
                update(KnowledgeBase)
                .where(KnowledgeBase.id == kb_id)
                .values(status="failed", error_code=code, updated_at=datetime.now(UTC))
            )

    async def _sync_documents(self, scope: ResourceScope, kb_id: UUID, remote: list[DocumentInfo]) -> None:
        """将 RAGFlow 状态映射到本地文档。

        Args:
            scope: 可信用户和空间。
            kb_id: 知识库标识。
            remote: RAGFlow 文档状态。
        """
        async with self.factory.begin() as session:
            kb = await self._kb(session, scope, kb_id, lock=True)
            if kb.backend != "ragflow":
                return
            rows = {
                row.ragflow_document_id: row
                for row in await session.scalars(
                    select(KnowledgeDocument).where(
                        KnowledgeDocument.kb_id == kb_id,
                        KnowledgeDocument.workspace_id == scope.workspace_id,
                        KnowledgeDocument.ragflow_document_id.is_not(None),
                        KnowledgeDocument.status.in_(("ready", "parsing", "failed")),
                    )
                )
            }
            now = datetime.now(UTC)
            for item in remote:
                doc = rows.get(item.document_id)
                if doc is None:
                    continue
                status = normalize_document_status(item.status)
                if status == RAGFLOW_PARSE_COMPLETED:
                    doc.status = "ready"
                    doc.error_code = None
                    doc.error_message = None
                elif status == "FAIL":
                    doc.status = "failed"
                    doc.error_code = "RAGFLOW_PARSE_FAILED"
                    doc.error_message = (item.error or "")[:500] or "解析失败，请检查知识库模型和解析配置后重试"
                elif status == "CANCEL":
                    doc.status = "failed"
                    doc.error_code = "RAGFLOW_PARSE_CANCELLED"
                    doc.error_message = "解析已取消"
                elif status in ("RUNNING", "UNSTART") and doc.status in ("parsing", "configuring"):
                    doc.status = "parsing"
                doc.progress = item.progress
                doc.chunk_count = item.chunk_count
                doc.token_count = item.token_count
                doc.updated_at = now
            await session.flush()
