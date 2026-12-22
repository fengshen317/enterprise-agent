"""知识库与文档元数据；权限归属由应用数据库维护。"""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.identity import User


class KnowledgeBase(Base):
    """一个应用知识库可包含共享和受限两个数据集。"""

    __tablename__ = "knowledge_bases"
    __table_args__ = (
        CheckConstraint(
            "visibility IN ('workspace', 'private')",
            name="visibility",
        ),
        CheckConstraint(
            "status IN ('creating', 'ready', 'failed', 'configuring', 'deleting', 'delete_failed')",
            name="status",
        ),
        CheckConstraint("length(trim(name)) > 0", name="name_nonempty"),
        CheckConstraint("config_version > 0", name="config_version_positive"),
        CheckConstraint("retrieval_top_k BETWEEN 1 AND 50", name="retrieval_top_k"),
        CheckConstraint("retrieval_threshold BETWEEN 0 AND 1", name="retrieval_threshold"),
        CheckConstraint("native_chunk_characters BETWEEN 256 AND 2048", name="native_chunk_characters"),
        CheckConstraint("native_overlap_characters BETWEEN 0 AND 128", name="native_overlap_characters"),
        CheckConstraint(
            "(control_kind IS NULL AND control_owner = '') OR "
            "(control_kind IS NOT NULL AND control_kind IN ('department', 'project') AND backend = 'native' "
            "AND length(trim(control_owner)) > 0)",
            name="controlled_library",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "owner_user_id"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_knowledge_bases_membership",
        ),
        ForeignKeyConstraint(
            ["control_group_id", "workspace_id"],
            ["knowledge_member_groups.id", "knowledge_member_groups.workspace_id"],
            name="fk_knowledge_bases_control_group",
        ),
        UniqueConstraint("id", "workspace_id", name="uq_knowledge_bases_id_workspace"),
        Index("ix_knowledge_bases_owner_updated", "workspace_id", "owner_user_id", "updated_at", "id"),
        Index("ix_knowledge_bases_workspace_visibility", "workspace_id", "visibility", "updated_at", "id"),
        Index(
            "uq_knowledge_bases_control_name",
            "workspace_id",
            "control_kind",
            text("lower(name)"),
            unique=True,
            postgresql_where=text("control_kind IS NOT NULL"),
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column()
    owner_user_id: Mapped[UUID] = mapped_column()
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    visibility: Mapped[str] = mapped_column(String(16), default="workspace", server_default="workspace")
    access_scope: Mapped[str] = mapped_column(String(16), default="workspace", server_default="workspace")
    permissions_revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    control_kind: Mapped[str | None] = mapped_column(String(16))
    control_owner: Mapped[str] = mapped_column(String(100), default="", server_default="")
    control_group_id: Mapped[UUID | None] = mapped_column()
    online_editing_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    status: Mapped[str] = mapped_column(String(20), default="creating", server_default="creating")
    ragflow_dataset_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    restricted_dataset_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    backend: Mapped[str] = mapped_column(String(16), default="ragflow", server_default="ragflow")
    migration_phase: Mapped[str | None] = mapped_column(String(16))
    migration_sequence: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    migration_verified_sequence: Mapped[int | None] = mapped_column(BigInteger)
    migration_release_sequence: Mapped[int | None] = mapped_column(BigInteger)
    replay_target: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    staged_embedding_model: Mapped[str | None] = mapped_column(String(200))
    staged_embedding_revision: Mapped[str | None] = mapped_column(String(100))
    legacy_embedding_model: Mapped[str | None] = mapped_column(String(200))
    legacy_embedding_revision: Mapped[str | None] = mapped_column(String(100))
    embedding_model: Mapped[str] = mapped_column(String(200), default="", server_default="")
    embedding_revision: Mapped[str] = mapped_column(String(100), default="", server_default="")
    vector_rebuild_status: Mapped[str] = mapped_column(String(16), default="idle", server_default="idle")
    parser_id: Mapped[str] = mapped_column(String(64), default="general", server_default="general")
    parse_type: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    parser_config: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    retrieval_top_k: Mapped[int] = mapped_column(Integer, default=5, server_default="5")
    retrieval_threshold: Mapped[float] = mapped_column(Float, default=0.2, server_default="0.2")
    answer_model_profile_id: Mapped[UUID | None] = mapped_column()
    reranker_model_profile_id: Mapped[UUID | None] = mapped_column()
    native_chunk_characters: Mapped[int] = mapped_column(Integer, default=512, server_default="512")
    native_overlap_characters: Mapped[int] = mapped_column(Integer, default=64, server_default="64")
    # 解析开关归属知识库，避免系统视觉服务强制应用到所有资料。
    native_visual_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    native_visual_profile_id: Mapped[str | None] = mapped_column(String(32))
    document_control_config: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    config_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeMemberGroup(Base):
    """按工作空间维护的部门组或项目组。"""

    __tablename__ = "knowledge_member_groups"
    __table_args__ = (
        UniqueConstraint("id", "workspace_id", name="uq_knowledge_member_groups_workspace"),
        UniqueConstraint("workspace_id", "kind", "name", name="uq_knowledge_member_groups_name"),
        CheckConstraint("kind IN ('department', 'project')", name="kind"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String(16))


class KnowledgeGroupMember(Base):
    """组成员关系受工作空间边界约束。"""

    __tablename__ = "knowledge_group_members"
    __table_args__ = (
        ForeignKeyConstraint(
            ["group_id", "workspace_id"],
            ["knowledge_member_groups.id", "knowledge_member_groups.workspace_id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "user_id"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            ondelete="CASCADE",
        ),
        Index("ix_knowledge_group_members_user", "workspace_id", "user_id", "group_id"),
    )
    group_id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column()


class KnowledgeLibraryGrant(Base):
    """某个成员或组在一座库中的单项角色。"""

    __tablename__ = "knowledge_library_grants"
    __table_args__ = (
        ForeignKeyConstraint(
            ["kb_id", "workspace_id"],
            ["knowledge_bases.id", "knowledge_bases.workspace_id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("subject_type IN ('user', 'group')", name="subject_type"),
        CheckConstraint("role IN ('reader','contributor','reviewer','publisher','manager','history')", name="role"),
    )
    kb_id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column()
    subject_type: Mapped[str] = mapped_column(String(8), primary_key=True)
    subject_id: Mapped[UUID] = mapped_column(primary_key=True)
    role: Mapped[str] = mapped_column(String(16), primary_key=True)


class KnowledgePermissionAudit(Base):
    """记录授权操作当时的对象、身份和完整策略。"""

    __tablename__ = "knowledge_permission_audits"
    __table_args__ = (
        Index("ix_knowledge_permission_audits_workspace", "workspace_id", "created_at", "id"),
        Index("ix_knowledge_permission_audits_target", "workspace_id", "target_id", "created_at", "id"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    actor_id: Mapped[UUID] = mapped_column()
    target_id: Mapped[UUID] = mapped_column()
    action: Mapped[str] = mapped_column(String(16))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeIndexRun(Base):
    """原生索引每次领取的持久化状态和解析配置快照。"""

    __tablename__ = "knowledge_index_runs"
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # 全文结构可能含图片，列表和诊断查询无需读取整份内容。
    document_ir: Mapped[dict[str, Any] | None] = mapped_column(JSONB, deferred=True)
    __table_args__ = (Index("ix_knowledge_index_runs_library", "workspace_id", "kb_id", "started_at", "id"),)
    id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    kb_id: Mapped[UUID] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="CASCADE"))
    document_id: Mapped[UUID] = mapped_column(ForeignKey("knowledge_documents.id", ondelete="CASCADE"))
    attempt: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))
    max_chunk_characters: Mapped[int] = mapped_column(Integer)
    overlap_characters: Mapped[int] = mapped_column(Integer)
    visual_service_url: Mapped[str | None] = mapped_column(String(500))
    visual_model: Mapped[str | None] = mapped_column(String(100))
    visual_revision: Mapped[str | None] = mapped_column(String(100))
    embedding_model: Mapped[str | None] = mapped_column(String(200))
    embedding_revision: Mapped[str | None] = mapped_column(String(100))
    chunk_count: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class KnowledgeVectorRebuildJob(Base):
    """一次知识库向量模型切换任务及其全库校验状态。"""

    __tablename__ = "knowledge_vector_rebuild_jobs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["kb_id", "workspace_id"],
            ["knowledge_bases.id", "knowledge_bases.workspace_id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "requested_by"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
        ),
        CheckConstraint("status IN ('queued','building','validating','completed','failed')", name="status"),
        UniqueConstraint("id", "kb_id", "workspace_id", name="uq_knowledge_vector_rebuild_jobs_scope"),
        Index("ix_knowledge_vector_rebuild_jobs_library", "workspace_id", "kb_id", "created_at", "id"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    kb_id: Mapped[UUID] = mapped_column()
    workspace_id: Mapped[UUID] = mapped_column()
    requested_by: Mapped[UUID] = mapped_column()
    source_model: Mapped[str] = mapped_column(String(200))
    source_revision: Mapped[str] = mapped_column(String(100))
    target_model: Mapped[str] = mapped_column(String(200))
    target_revision: Mapped[str] = mapped_column(String(100))
    target_dimensions: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default="queued", server_default="queued")
    total_items: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    completed_items: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    failed_items: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class KnowledgeVectorRebuildItem(Base):
    """一个原生文档在候选向量空间中的独立重建任务。"""

    __tablename__ = "knowledge_vector_rebuild_items"
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "kb_id", "workspace_id"],
            [
                "knowledge_vector_rebuild_jobs.id",
                "knowledge_vector_rebuild_jobs.kb_id",
                "knowledge_vector_rebuild_jobs.workspace_id",
            ],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["knowledge_documents.id", "knowledge_documents.workspace_id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("status IN ('queued','building','completed','failed')", name="status"),
        UniqueConstraint("job_id", "document_id", name="uq_knowledge_vector_rebuild_items_document"),
        Index("ix_knowledge_vector_rebuild_items_queue", "status", "created_at", "id"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    job_id: Mapped[UUID] = mapped_column()
    kb_id: Mapped[UUID] = mapped_column()
    workspace_id: Mapped[UUID] = mapped_column()
    document_id: Mapped[UUID] = mapped_column()
    source_run_id: Mapped[UUID] = mapped_column(ForeignKey("knowledge_index_runs.id", ondelete="RESTRICT"))
    source_sha256: Mapped[str] = mapped_column(String(64))
    expected_chunk_count: Mapped[int] = mapped_column(Integer)
    target_run_id: Mapped[UUID | None] = mapped_column(ForeignKey("knowledge_index_runs.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(16), default="queued", server_default="queued")
    error_code: Mapped[str | None] = mapped_column(String(64))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class KnowledgeMigrationChange(Base):
    """单库业务变更，顺序与持有库行锁的写入事务一致。"""

    __tablename__ = "knowledge_migration_changes"
    kb_id: Mapped[UUID] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="CASCADE"), primary_key=True)
    sequence: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    kind: Mapped[str] = mapped_column(String(24))
    document_id: Mapped[UUID | None] = mapped_column()
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeDocument(Base):
    """原始文档元数据；RAGFlow 文档 ID 不返回前端。"""

    __tablename__ = "knowledge_documents"
    enforce_edit_baseline: Mapped[bool] = mapped_column(default=False, server_default="false")
    edit_baseline_id: Mapped[UUID | None] = mapped_column()
    editor_user_ids: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    __table_args__ = (
        CheckConstraint(
            "status IN ('uploading', 'uploaded', 'configuring', 'parsing', 'ready', 'failed', "
            "'deleting', 'delete_failed')",
            name="status",
        ),
        CheckConstraint("length(trim(name)) > 0", name="name_nonempty"),
        CheckConstraint("size >= 0", name="size_nonnegative"),
        CheckConstraint("chunk_count >= 0 AND token_count >= 0", name="counts_nonnegative"),
        ForeignKeyConstraint(
            ["kb_id", "workspace_id"],
            ["knowledge_bases.id", "knowledge_bases.workspace_id"],
            name="fk_knowledge_documents_kb_workspace",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["folder_id", "kb_id", "workspace_id"],
            ["knowledge_folders.id", "knowledge_folders.kb_id", "knowledge_folders.workspace_id"],
            name="fk_knowledge_documents_folder_scope",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("id", "workspace_id", name="uq_knowledge_documents_id_workspace"),
        ForeignKeyConstraint(
            ["version_root_id", "workspace_id"],
            ["knowledge_documents.id", "knowledge_documents.workspace_id"],
            name="fk_knowledge_documents_version_root",
        ),
        UniqueConstraint("version_root_id", "version_number", name="uq_knowledge_documents_version"),
        Index(
            "uq_knowledge_documents_current_version",
            text("coalesce(version_root_id, id)"),
            unique=True,
            postgresql_where=text("is_current"),
        ),
        Index("ix_knowledge_documents_restricted_kb", "kb_id", postgresql_where=text("restricted")),
        Index("ix_knowledge_documents_kb_created", "kb_id", "created_at", "id"),
        Index("ix_knowledge_documents_kb_folder", "kb_id", "folder_id"),
        Index("ix_knowledge_documents_workspace_status", "workspace_id", "status", "updated_at"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    kb_id: Mapped[UUID] = mapped_column()
    folder_id: Mapped[UUID | None] = mapped_column()
    workspace_id: Mapped[UUID] = mapped_column()
    # 独立索引进程也会更新文档，声明外键时确保上传者表已注册。
    uploaded_by_user_id: Mapped[UUID] = mapped_column(ForeignKey(User.__table__.c.id))
    restricted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    ragflow_document_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    mime: Mapped[str] = mapped_column(String(100), default="application/octet-stream")
    size: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    sha256: Mapped[str] = mapped_column(String(64))
    object_key: Mapped[str | None] = mapped_column(String(512), unique=True)
    preview_key: Mapped[str | None] = mapped_column(String(512))
    preview_status: Mapped[str | None] = mapped_column(String(16))
    preview_run_id: Mapped[UUID | None] = mapped_column()
    preview_lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    active_run_id: Mapped[UUID | None] = mapped_column()
    staged_run_id: Mapped[UUID | None] = mapped_column()
    staged_sha256: Mapped[str | None] = mapped_column(String(64))
    staged_chunk_count: Mapped[int | None] = mapped_column()
    legacy_index_state: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    pending_run_id: Mapped[UUID | None] = mapped_column()
    index_lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    index_attempt: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    version_root_id: Mapped[UUID | None] = mapped_column()
    version_number: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    change_summary: Mapped[str] = mapped_column(Text, default="", server_default="")
    upload_idempotency_key: Mapped[str | None] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20), default="uploading", server_default="uploading")
    error_code: Mapped[str | None] = mapped_column(String(64))
    progress: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    error_message: Mapped[str | None] = mapped_column(Text)
    parse_config: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    native_config_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    parse_config_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    chunk_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    token_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeFolder(Base):
    """库内目录只负责组织文件，不改变库和文件的读取权限。"""

    __tablename__ = "knowledge_folders"
    __table_args__ = (
        ForeignKeyConstraint(
            ["kb_id", "workspace_id"],
            ["knowledge_bases.id", "knowledge_bases.workspace_id"],
            name="fk_knowledge_folders_library",
            ondelete="CASCADE",
        ),
        UniqueConstraint("id", "kb_id", "workspace_id", name="uq_knowledge_folders_scope"),
        ForeignKeyConstraint(
            ["parent_id", "kb_id", "workspace_id"],
            ["knowledge_folders.id", "knowledge_folders.kb_id", "knowledge_folders.workspace_id"],
            name="fk_knowledge_folders_parent",
            ondelete="RESTRICT",
        ),
        CheckConstraint("length(trim(name)) > 0", name="name_nonempty"),
        Index(
            "uq_knowledge_folders_sibling",
            "kb_id",
            text("coalesce(parent_id::text, '')"),
            text("lower(name)"),
            unique=True,
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    kb_id: Mapped[UUID] = mapped_column()
    workspace_id: Mapped[UUID] = mapped_column()
    parent_id: Mapped[UUID | None] = mapped_column()
    name: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeIndexedChunk(Base):
    """原生索引片段与原文位置，读取时按文档及生效运行复核。"""

    __tablename__ = "knowledge_indexed_chunks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["knowledge_documents.id", "knowledge_documents.workspace_id"],
            name="fk_knowledge_indexed_chunks_document",
            ondelete="CASCADE",
        ),
        UniqueConstraint("document_id", "run_id", "ordinal", name="uq_knowledge_indexed_chunks_ordinal"),
        Index("ix_knowledge_indexed_chunks_identifiers", "identifier_terms", postgresql_using="gin"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    document_id: Mapped[UUID] = mapped_column()
    workspace_id: Mapped[UUID] = mapped_column()
    run_id: Mapped[UUID] = mapped_column()
    ordinal: Mapped[int] = mapped_column()
    content: Mapped[str] = mapped_column(Text)
    positions: Mapped[list[object]] = mapped_column(JSONB)
    identifier_terms: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))


DocumentOperationKind = Literal["submit", "release", "parse"]


class KnowledgeDocumentOperation(Base):
    """与文档写入同事务提交的操作回执，随物理版本删除。"""

    __tablename__ = "knowledge_document_operations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["knowledge_documents.id", "knowledge_documents.workspace_id"],
            ondelete="CASCADE",
            name="fk_knowledge_document_operations_document",
        ),
        CheckConstraint("operation IN ('submit', 'release', 'parse')", name="operation"),
    )

    document_id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(primary_key=True)
    actor_id: Mapped[UUID] = mapped_column(primary_key=True)
    operation_id: Mapped[UUID] = mapped_column(primary_key=True)
    write_request_id: Mapped[str | None] = mapped_column(String(32))
    operation: Mapped[DocumentOperationKind] = mapped_column(String(12))
    payload_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeDocumentGrant(Base):
    """受限文档的显式读取授权，授权人与文档必须属于同一空间。"""

    __tablename__ = "knowledge_document_grants"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["knowledge_documents.id", "knowledge_documents.workspace_id"],
            name="fk_knowledge_document_grants_document",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "user_id"],
            ["workspace_memberships.workspace_id", "workspace_memberships.user_id"],
            name="fk_knowledge_document_grants_membership",
            ondelete="CASCADE",
        ),
        Index("ix_knowledge_document_grants_member", "workspace_id", "user_id", "document_id"),
    )
    document_id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column()
