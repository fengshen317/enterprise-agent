"""由 PostgreSQL 驱动的原生知识库构建与召回。"""

import asyncio
import hashlib
import logging
import re
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import perf_counter
from uuid import UUID, uuid4, uuid5

from sqlalchemy import ColumnElement, and_, case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import ApplicationError
from app.models.knowledge import (
    KnowledgeBase,
    KnowledgeDocument,
    KnowledgeDocumentGrant,
    KnowledgeIndexedChunk,
    KnowledgeIndexRun,
    KnowledgeVectorRebuildItem,
    KnowledgeVectorRebuildJob,
)
from app.schemas.auth import ResourceScope
from app.schemas.knowledge import KnowledgeChunk
from app.services.config_service import ConfigService
from app.services.embedding_profiles import EmbeddingProfiles
from app.services.image_understanding import ImagePolicy, ImageRuntime
from app.services.knowledge_figures import flow_scope, retrieval_positions
from app.services.knowledge_hybrid import hybrid_scores
from app.services.knowledge_ir import DocumentIR
from app.services.knowledge_migration import (
    READ_ONLY_MIGRATION_PHASES,
    REPLAY_LEGACY_PHASE,
    complete_native_upload,
    document_snapshot,
    migration_changes,
)
from app.services.knowledge_objects import KnowledgeObjectError, KnowledgeObjectNotFound, S3KnowledgeObjectStore
from app.services.knowledge_parsing import KnowledgeParsingError, ParsedKnowledgeChunk, parse_knowledge_document
from app.services.knowledge_permissions import library_visible
from app.services.knowledge_previews import KnowledgePreviews, convert_legacy_office
from app.services.knowledge_review_batch import ReviewSession
from app.services.knowledge_strategy import ChunkOptions
from app.services.knowledge_text import chinese_anchors, evidence_weight, index_positions, index_text, reading_text
from app.services.knowledge_vectors import KnowledgeVectors
from app.services.knowledge_visual_profiles import KnowledgeVisualProfiles
from app.services.provider_health import ProviderHealth

logger = logging.getLogger(__name__)
POLL_SECONDS = 2
BUILD_TIMEOUT_SECONDS = 480
_PRECISE_TIMEOUT_SECONDS = 1800
_CHECKPOINT_SECONDS = 30
LEASE_SECONDS = 600
MAX_ATTEMPTS = 3
NATIVE_CONFIG_VERSION = 1
RUN_QUERY_BATCH_SIZE = 500
UPLOAD_RECONCILIATION_SECONDS = 120
RRF_OFFSET = 60
_MIN_RECALL_CANDIDATES = 64
_MAX_RECALL_CANDIDATES = 128
_MAX_INDEX_PAIRS = 320
_MIN_QUESTION_PAIRS = 4
_MIN_SHARED_PAIRS = 3
MIGRATION_CHECK_CONCURRENCY = 8
CLAIMED_PROGRESS = 0.03
ORIGINAL_READ_PROGRESS = 0.10
TEXT_EXTRACTED_PROGRESS = 0.30
VECTORS_WRITTEN_PROGRESS = 0.95
IDENTIFIER_PATTERN = re.compile(r"[A-Z0-9]+(?:[-_./][A-Z0-9]+)*", re.ASCII)
SHORT_OVERVIEW_CHUNKS = 16


def outline(chunks: list[ParsedKnowledgeChunk]) -> list[dict[str, object]]:
    """每个父块保留首段原文与序号，限制批次摘要的体积。"""
    entries: list[dict[str, object]] = []
    seen: set[object] = set()
    for ordinal, chunk in enumerate(chunks):
        pos = chunk.positions[0] if chunk.positions else {}
        if not isinstance(pos, dict) or pos.get("generated"):
            continue
        key = pos.get("parent_id", pos.get("section") or pos.get("page") or ordinal)
        if key not in seen:
            seen.add(key)
            entries.append({"ordinal": ordinal, "title": str(pos.get("section", ""))[:128],
                            "excerpt": reading_text(chunk.text, chunk.positions)[:200]})
        if len(entries) >= 128:
            break
    return entries


def overview_topic(query: str) -> str:
    """提取带明确主题的概览问句，避免仅凭年份或会话指代检索。"""
    text = unicodedata.normalize("NFKC", query).strip()
    text = re.sub(r"(?<=[\u4e00-\u9fff0-9])[ \t]+(?=[\u4e00-\u9fff])", "", text)
    match = re.fullmatch(r"(.+?)(?:都|主要|具体)?(?:讲了|说了|介绍了)(?:什么|哪些)(?:内容|方面)?[呢吗?。!]*", text)
    if not match:
        return ""
    topic = re.sub(r"^(?:请问|请帮我|帮我|关于)", "", match[1]).strip(" 《》「」:，,")
    if re.fullmatch(r"(?:刚才|之前|上次|前面|今天|昨天|刚刚)?(?:你|我|我们|他|她|大家|这|那)?", topic):
        return ""
    if len(topic) > 80 or len(re.findall(r"[a-zA-Z\u4e00-\u9fff]", topic.replace("年", ""))) < 2:
        return ""
    return topic


def query_terms(query: str) -> list[str]:
    """按显式词组和中文问句边界提取少量关键词，避免将通用问法当作证据。"""
    if topic := overview_topic(query):
        return [topic.lower()]
    parts = re.split(
        r"请问|请帮我|帮我|请|简述|介绍|总结|概括|有哪些|哪些|什么|怎么|如何|讲了|说了|内容|主要|一下|多少|是什么|的|是|[^\w]+",
        unicodedata.normalize("NFKC", query).lower(),
    )
    return list(dict.fromkeys(s[:80] for s in parts if len(s) >= 2 and s not in {
        "这份", "这篇", "报告", "文档", "文件", "总结", "全文", "查询", "关于", "分析",
    }))[:6]


def identifier_terms(value: str) -> list[str]:
    """统一全半角和大小写，保留带字母的编号或多段编号。"""
    tokens = IDENTIFIER_PATTERN.findall(unicodedata.normalize("NFKC", value).upper())
    return list(
        dict.fromkeys(
            token
            for token in tokens
            if len(token) >= 3
            and any(c.isdigit() for c in token)
            and (any(c.isalpha() for c in token) or any(c in "-_./" for c in token))
        )
    )


def index_terms(value: str) -> list[str]:
    """共用现有 GIN 索引，中文邻接词和原有英文编号字符集不重叠。"""
    return [*identifier_terms(value), *chinese_anchors(value, _MAX_INDEX_PAIRS)]


@dataclass(frozen=True, slots=True)
class KnowledgeBuild:
    """独立运行的输入快照，旧进程迟到时只会写到旧运行。"""

    id: UUID
    document_id: UUID
    kb_id: UUID
    workspace_id: UUID
    filename: str
    object_key: str
    digest: str
    model: str
    revision: str
    attempt: int
    shadow: bool = False
    max_chunk_characters: int = 512
    overlap_characters: int = 64
    visual_service_url: str | None = None
    image_policy: ImagePolicy | None = None
    structure_enabled: bool = True
    parent_characters: int = 1500
    chunk_options: ChunkOptions | None = None


@dataclass(frozen=True, slots=True)
class VectorRebuildWork:
    """逐文件重新嵌入的持久化任务快照。"""

    item_id: UUID
    job_id: UUID
    kb_id: UUID
    workspace_id: UUID
    document_id: UUID
    source_run_id: UUID
    source_sha256: str
    expected_chunk_count: int
    model: str
    revision: str
    dimensions: int


async def has_retirement_blockers(session: AsyncSession) -> bool:
    """旧引擎库、试切库及正在准备回放的库均阻止退役。"""
    check = select(KnowledgeBase.id).where(
        or_(
            KnowledgeBase.backend != "native",
            KnowledgeBase.migration_phase.in_(READ_ONLY_MIGRATION_PHASES),
        )
    )
    return bool(await session.scalar(select(check.exists())))


class NativeKnowledge:
    """持久化处理原件并把检索权限留在 PostgreSQL。"""

    def __init__(
        self,
        factory: async_sessionmaker[AsyncSession],
        settings: Settings,
        objects: S3KnowledgeObjectStore,
        vectors: KnowledgeVectors,
    ) -> None:
        """绑定独立 session 工厂与机房内服务。"""
        self.factory = factory
        self.settings = settings
        self.objects = objects
        self.vectors = vectors
        self.embedding_profiles = EmbeddingProfiles(factory, settings)
        self.visual_profiles = KnowledgeVisualProfiles(factory, settings)
        self.provider_health = ProviderHealth()

    @classmethod
    def configured(cls, factory: async_sessionmaker[AsyncSession], settings: Settings) -> "NativeKnowledge":
        """从同一配置构造 API 与后台进程使用的服务。"""
        required = (
            settings.knowledge_s3_url,
            settings.knowledge_qdrant_url,
            settings.knowledge_s3_bucket,
            settings.knowledge_s3_access_key.get_secret_value(),
            settings.knowledge_s3_secret_key.get_secret_value(),
        )
        if not all(value.strip() for value in required):
            raise ValueError("原生知识库需要配置 MinIO 和 Qdrant")
        return cls(
            factory,
            settings,
            S3KnowledgeObjectStore(
                settings.knowledge_s3_url,
                settings.knowledge_s3_bucket,
                settings.knowledge_s3_access_key.get_secret_value(),
                settings.knowledge_s3_secret_key.get_secret_value(),
                settings.knowledge_s3_region,
            ),
            KnowledgeVectors(settings),
        )

    async def aclose(self) -> None:
        """释放 MinIO、嵌入模型和 Qdrant 客户端。"""
        try:
            await self.vectors.aclose()
        finally:
            await asyncio.to_thread(self.objects.close)

    async def set_migration_phase(self, kb_id: UUID, phase: str) -> int:
        """原子切换单库试读、恢复旧路由或暂停回放目标库写入。"""
        verified = await self._verify_staged(kb_id) if phase == "trial" else None
        async with self.factory.begin() as session:
            kb = await session.get(KnowledgeBase, kb_id, with_for_update=True)
            if kb is None or kb.status != "ready":
                raise ApplicationError("KNOWLEDGE_NOT_READY", "只能切换已就绪的知识库", 409)
            docs = list(
                await session.scalars(
                    select(KnowledgeDocument)
                    .where(
                        KnowledgeDocument.kb_id == kb_id,
                        KnowledgeDocument.workspace_id == kb.workspace_id,
                    )
                    .order_by(KnowledgeDocument.id)
                    .with_for_update()
                )
            )
            if phase in {"replay", "resume"}:
                allowed = {"released", "replay"}
                if phase == "resume":
                    allowed.add(REPLAY_LEGACY_PHASE)
                if kb.backend != "native" or kb.migration_phase not in allowed:
                    raise ApplicationError("KNOWLEDGE_MIGRATION_STATE", "只有已放开写入的迁移库可准备回放", 409)
                if phase == "replay" and any(
                    doc.status in {"uploading", "uploaded", "parsing", "configuring"} for doc in docs
                ):
                    raise ApplicationError("KNOWLEDGE_MIGRATION_INCOMPLETE", "请等待进行中的上传和索引完成", 409)
                kb.migration_phase = "replay" if phase == "replay" else "released"
            elif phase == "trial":
                if kb.backend != "ragflow" or kb.migration_phase != "staging":
                    raise ApplicationError("KNOWLEDGE_MIGRATION_STATE", "此库尚未处于影子索引阶段", 409)
                if (kb.staged_embedding_model, kb.staged_embedding_revision) != (
                    self.settings.knowledge_embedding_model,
                    self.settings.knowledge_embedding_revision,
                ):
                    raise ApplicationError("KNOWLEDGE_MIGRATION_MODEL_CHANGED", "嵌入配置与暂存索引不符", 409)
                if not docs or any(
                    doc.status not in {"ready", "failed"}
                    or doc.staged_run_id is None
                    or doc.staged_sha256 != doc.sha256
                    or not doc.staged_chunk_count
                    for doc in docs
                ):
                    raise ApplicationError("KNOWLEDGE_MIGRATION_INCOMPLETE", "仍有未对账或处理中原件", 409)
                current = {(doc.id, doc.staged_run_id, doc.sha256, doc.size, doc.staged_chunk_count) for doc in docs}
                if (kb.migration_sequence, current) != verified:
                    raise ApplicationError("KNOWLEDGE_MIGRATION_INCOMPLETE", "核验期间文档清单已变化，请重新核验", 409)
                for doc in docs:
                    doc.legacy_index_state = {
                        "status": doc.status,
                        "progress": doc.progress,
                        "chunk_count": doc.chunk_count,
                        "token_count": doc.token_count,
                        "error_code": doc.error_code,
                        "error_message": doc.error_message,
                    }
                    doc.object_key = f"ws/{kb.workspace_id}/kb/{kb.id}/doc/{doc.id}/original"
                    doc.active_run_id = doc.staged_run_id
                    doc.status = "ready"
                    doc.progress, doc.chunk_count, doc.token_count = 1, doc.staged_chunk_count or 0, 0
                    doc.error_code, doc.error_message = None, None
                kb.legacy_embedding_model, kb.legacy_embedding_revision = kb.embedding_model, kb.embedding_revision
                kb.embedding_model = self.settings.knowledge_embedding_model
                kb.embedding_revision = self.settings.knowledge_embedding_revision
                kb.backend, kb.migration_phase = "native", "trial"
                kb.migration_verified_sequence = kb.migration_sequence
            elif kb.backend != "native" or kb.migration_phase != "trial":
                raise ApplicationError("KNOWLEDGE_MIGRATION_STATE", "只允许处理处于只读试切的知识库", 409)
            elif phase == "rollback":
                if any(doc.legacy_index_state is None for doc in docs):
                    raise ApplicationError("KNOWLEDGE_MIGRATION_INCOMPLETE", "旧索引快照不完整", 409)
                for doc in docs:
                    for name, value in (doc.legacy_index_state or {}).items():
                        setattr(doc, name, value)
                    doc.legacy_index_state = None
                    doc.object_key, doc.active_run_id = None, None
                kb.embedding_model = kb.legacy_embedding_model or ""
                kb.embedding_revision = kb.legacy_embedding_revision or ""
                kb.backend, kb.migration_phase = "ragflow", "staging"
                kb.migration_verified_sequence = None
            elif phase == "release":
                kb.migration_phase = "released"
                kb.migration_release_sequence = kb.migration_sequence
            else:
                raise ValueError("未知迁移状态")
            kb.updated_at = datetime.now(UTC)
            return len(docs)

    async def _verify_staged(self, kb_id: UUID) -> tuple[int, set[tuple[UUID, UUID | None, str, int, int | None]]]:
        """在加写锁前逐份核验真实原件与索引点数。"""
        async with self.factory() as session:
            kb = await session.get(KnowledgeBase, kb_id)
            if kb is None or kb.backend != "ragflow" or kb.migration_phase != "staging":
                raise ApplicationError("KNOWLEDGE_MIGRATION_STATE", "此库尚未处于影子索引阶段", 409)
            if (kb.staged_embedding_model, kb.staged_embedding_revision) != (
                self.settings.knowledge_embedding_model,
                self.settings.knowledge_embedding_revision,
            ):
                raise ApplicationError("KNOWLEDGE_MIGRATION_MODEL_CHANGED", "嵌入配置与暂存索引不符", 409)
            docs = list(await session.scalars(select(KnowledgeDocument).where(KnowledgeDocument.kb_id == kb.id)))
        collection = self.vectors.collection(
            self.settings.knowledge_embedding_model,
            self.settings.knowledge_embedding_revision,
        )

        async def check(doc: KnowledgeDocument) -> None:
            """核验已登记的对象和确定性运行 ID。"""
            if doc.staged_run_id is None or doc.staged_sha256 != doc.sha256 or not doc.staged_chunk_count:
                raise ApplicationError("KNOWLEDGE_MIGRATION_INCOMPLETE", "尚有未完成原生索引的文档", 409)
            key = f"ws/{kb.workspace_id}/kb/{kb.id}/doc/{doc.id}/original"
            try:
                head = await self.objects.head(key)
            except KnowledgeObjectError as exc:
                raise ApplicationError("KNOWLEDGE_MIGRATION_INCOMPLETE", f"无法核验原件 {doc.id}", 409) from exc
            if (
                head.content_length != doc.size
                or head.sha256 != doc.sha256
                or await self.vectors.count_run(collection, doc.staged_run_id) != doc.staged_chunk_count
            ):
                raise ApplicationError("KNOWLEDGE_MIGRATION_INCOMPLETE", f"原件或向量点未对账 {doc.id}", 409)

        for offset in range(0, len(docs), MIGRATION_CHECK_CONCURRENCY):
            await asyncio.gather(*(check(doc) for doc in docs[offset : offset + MIGRATION_CHECK_CONCURRENCY]))
        return kb.migration_sequence, {
            (doc.id, doc.staged_run_id, doc.sha256, doc.size, doc.staged_chunk_count) for doc in docs
        }

    async def prepare_replay(self, kb_id: UUID, *, freeze: bool = True) -> dict[str, object]:
        """冻结内容写入，核验并导出同一库水位的原件、版本、授权与变更。"""
        if freeze:
            await self.set_migration_phase(kb_id, "replay")
        async with self.factory.begin() as session:
            kb = await session.get(KnowledgeBase, kb_id, with_for_update=True)
            if kb is None or kb.migration_phase != "replay":
                raise ApplicationError("KNOWLEDGE_MIGRATION_STATE", "此库已退出回放准备", 409)
            sequence = kb.migration_sequence
            docs = list(
                await session.scalars(
                    select(KnowledgeDocument)
                    .where(
                        KnowledgeDocument.kb_id == kb_id,
                        KnowledgeDocument.workspace_id == kb.workspace_id,
                    )
                    .order_by(KnowledgeDocument.version_number, KnowledgeDocument.id)
                )
            )
            grants = (
                await session.execute(
                    select(
                        KnowledgeDocumentGrant.document_id,
                        KnowledgeDocumentGrant.user_id,
                    )
                    .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeDocumentGrant.document_id)
                    .where(
                        KnowledgeDocument.kb_id == kb_id,
                        KnowledgeDocumentGrant.workspace_id == kb.workspace_id,
                    )
                    .order_by(KnowledgeDocumentGrant.document_id, KnowledgeDocumentGrant.user_id)
                )
            ).all()
            readers: dict[UUID, list[str]] = {}
            for doc_id, user_id in grants:
                readers.setdefault(doc_id, []).append(str(user_id))
            report: dict[str, object] = {
                "library_id": str(kb_id),
                "workspace_id": str(kb.workspace_id),
                "sequence": sequence,
                "release_sequence": kb.migration_release_sequence,
                "verified_sequence": kb.migration_verified_sequence,
                "legacy": {
                    "shared_dataset_id": kb.ragflow_dataset_id,
                    "restricted_dataset_id": kb.restricted_dataset_id,
                    "embedding_model": kb.legacy_embedding_model,
                    "embedding_revision": kb.legacy_embedding_revision,
                },
                "parser": {"id": kb.parser_id, "type": kb.parse_type, "config": kb.parser_config},
                "documents": [
                    {**document_snapshot(doc), "readers": readers.get(doc.version_root_id or doc.id, [])}
                    for doc in docs
                ],
                "changes": await migration_changes(session, kb_id, kb.migration_release_sequence or 0),
            }

        async def check(doc: KnowledgeDocument) -> None:
            """只核对本轮必须回放的原件，删除项保留逻辑墓碑。"""
            if not doc.object_key:
                raise ApplicationError("KNOWLEDGE_MIGRATION_INCOMPLETE", f"缺少版本原件 {doc.id}", 409)
            try:
                head = await self.objects.head(doc.object_key)
            except KnowledgeObjectError as exc:
                raise ApplicationError("KNOWLEDGE_MIGRATION_INCOMPLETE", f"无法读取版本原件 {doc.id}", 409) from exc
            if head.content_length != doc.size or head.sha256 != doc.sha256:
                raise ApplicationError("KNOWLEDGE_MIGRATION_INCOMPLETE", f"版本原件校验不匹配 {doc.id}", 409)

        active_docs = [doc for doc in docs if doc.status not in {"deleting", "delete_failed"}]
        for offset in range(0, len(active_docs), MIGRATION_CHECK_CONCURRENCY):
            await asyncio.gather(*(check(doc) for doc in active_docs[offset : offset + MIGRATION_CHECK_CONCURRENCY]))
        async with self.factory() as session:
            current = await session.get(KnowledgeBase, kb_id)
            if current is None or (current.migration_phase, current.migration_sequence) != ("replay", sequence):
                raise ApplicationError("KNOWLEDGE_MIGRATION_INCOMPLETE", "核验期间授权或库状态已变化，请重新核验", 409)
        return report

    async def begin_staging(self, kb_id: UUID) -> None:
        """先启动业务变更捕获，再读取旧库清单。"""
        async with self.factory.begin() as session:
            kb = await session.get(KnowledgeBase, kb_id, with_for_update=True)
            if kb is None or kb.backend != "ragflow" or kb.status != "ready":
                raise ApplicationError("KNOWLEDGE_MIGRATION_STATE", "只允许暂存已就绪的旧引擎库", 409)
            kb.migration_phase = "staging"

    async def _claim(self) -> KnowledgeBuild | None:
        """领取待处理文档，接管超时任务时分配新的运行 ID。"""
        now = datetime.now(UTC)
        async with self.factory.begin() as session:
            row = (
                await session.execute(
                    select(KnowledgeDocument, KnowledgeBase)
                    .join(KnowledgeBase, KnowledgeBase.id == KnowledgeDocument.kb_id)
                    .where(
                        KnowledgeBase.backend == "native",
                        KnowledgeBase.status == "ready",
                        KnowledgeBase.vector_rebuild_status.not_in(("queued", "building", "validating")),
                        KnowledgeDocument.object_key.is_not(None),
                        or_(
                            KnowledgeDocument.status == "uploaded",
                            (KnowledgeDocument.status == "parsing") & (KnowledgeDocument.index_lease_until <= now),
                        ),
                    )
                    .order_by(KnowledgeDocument.updated_at, KnowledgeDocument.id)
                    .limit(1)
                    .with_for_update(of=KnowledgeDocument, skip_locked=True)
                )
            ).first()
            if row is None:
                return None
            doc, kb = row
            fallback_visual_profile_id = kb.native_visual_profile_id
            if fallback_visual_profile_id is None:
                active_visual = await self.visual_profiles.view()
                if active_visual.profile is not None and active_visual.profile.enabled:
                    fallback_visual_profile_id = active_visual.active_profile_id
            snapshot = doc.native_config_snapshot or {
                "version": NATIVE_CONFIG_VERSION,
                "embedding_model": kb.embedding_model,
                "embedding_revision": kb.embedding_revision,
                "max_chunk_characters": kb.native_chunk_characters,
                "long_span_overlap_characters": kb.native_overlap_characters,
                "visual_parse_enabled": kb.native_visual_enabled,
                "visual_profile_id": fallback_visual_profile_id,
                "chunk_options": (kb.parser_config or {}).get("chunk_options"),
                "structure_enabled": (kb.parser_config or {}).get("structure_enabled", True),
                "parent_characters": (kb.parser_config or {}).get("parent_characters", 1500),
            }
            try:
                model = str(snapshot["embedding_model"])
                model_revision = str(snapshot["embedding_revision"])
                max_chunk_characters = int(snapshot["max_chunk_characters"])
                overlap_characters = int(snapshot["long_span_overlap_characters"])
                visual_enabled = snapshot["visual_parse_enabled"]
                visual_profile_id = snapshot.get("visual_profile_id")
                if (
                    snapshot.get("version") != NATIVE_CONFIG_VERSION
                    or not model
                    or not isinstance(visual_enabled, bool)
                    or not 256 <= max_chunk_characters <= 2048
                    or not 0 <= overlap_characters <= 128
                ):
                    raise ValueError("invalid native parse snapshot")
                if visual_profile_id is not None and not isinstance(visual_profile_id, str):
                    raise ValueError("invalid visual profile identity")
            except (KeyError, TypeError, ValueError) as exc:
                raise ApplicationError("KNOWLEDGE_PARSE_SNAPSHOT_INVALID", "文档解析配置快照无效", 409) from exc
            if doc.native_config_snapshot is None:
                doc.native_config_snapshot = snapshot
            if visual_profile_id is None:
                visual_service_url, visual_model, visual_revision = None, None, None
            else:
                visual_service_url, visual_model, visual_revision = await self.visual_profiles.resolve(
                    visual_profile_id
                )
            if not visual_enabled:
                visual_service_url = None
            if doc.index_attempt >= MAX_ATTEMPTS:
                previous_run_id = doc.pending_run_id
                doc.status = "failed"
                doc.error_code = "KNOWLEDGE_INDEX_TIMEOUT"
                doc.error_message = "多次处理未在期限内完成，可手动重试"
                doc.pending_run_id = None
                doc.index_lease_until = None
                if previous_run_id:
                    previous = await session.get(KnowledgeIndexRun, previous_run_id)
                    if previous and previous.status == "running":
                        previous.status = "failed"
                        previous.error_code = "KNOWLEDGE_INDEX_TIMEOUT"
                        previous.finished_at = now
                return None
            if doc.object_key is None:
                return None
            run_id = uuid4()
            if doc.pending_run_id:
                previous = await session.get(KnowledgeIndexRun, doc.pending_run_id)
                if previous and previous.status == "running":
                    previous.status = "superseded"
                    previous.finished_at = now
            doc.pending_run_id = run_id
            doc.index_lease_until = now + timedelta(seconds=LEASE_SECONDS)
            doc.index_attempt += 1
            doc.status = "parsing"
            doc.progress = CLAIMED_PROGRESS
            doc.error_code = doc.error_message = None
            doc.updated_at = now
            session.add(
                KnowledgeIndexRun(
                    id=run_id,
                    workspace_id=kb.workspace_id,
                    kb_id=kb.id,
                    document_id=doc.id,
                    attempt=doc.index_attempt,
                    status="running",
                    details={"chunk_options": snapshot.get("chunk_options"),
                             "structure_enabled": snapshot.get("structure_enabled", True),
                             "parent_characters": snapshot.get("parent_characters", 1500),
                             "image_policy": snapshot.get("image_policy")},
                    max_chunk_characters=max_chunk_characters,
                    overlap_characters=overlap_characters,
                    visual_service_url=visual_service_url,
                    visual_model=visual_model,
                    visual_revision=visual_revision,
                    embedding_model=model,
                    embedding_revision=model_revision,
                )
            )
            return KnowledgeBuild(
                run_id,
                doc.id,
                kb.id,
                kb.workspace_id,
                doc.name,
                doc.object_key,
                doc.sha256,
                model,
                model_revision,
                doc.index_attempt,
                max_chunk_characters=max_chunk_characters,
                overlap_characters=overlap_characters,
                visual_service_url=visual_service_url,
                image_policy=ImagePolicy.model_validate(snapshot["image_policy"])
                if visual_enabled and snapshot.get("image_policy") else None,
                chunk_options=ChunkOptions.model_validate(snapshot["chunk_options"])
                if snapshot.get("chunk_options") else None,
                structure_enabled=bool(snapshot.get("structure_enabled", True)),
                parent_characters=int(snapshot.get("parent_characters", 1500)),
            )

    async def stage(self, document_id: UUID, object_key: str, digest: str) -> str:
        """索引已校验的旧原件，不修改旧库文档的当前状态。"""
        async with self.factory.begin() as session:
            doc = await session.get(KnowledgeDocument, document_id)
            if doc is None or doc.sha256 != digest:
                return "source_changed"
            kb = await session.get(KnowledgeBase, doc.kb_id, with_for_update=True)
            if kb is None or kb.backend != "ragflow" or kb.status != "ready":
                return "source_changed"
            model, revision = self.settings.knowledge_embedding_model, self.settings.knowledge_embedding_revision
            if kb.staged_embedding_model is None:
                kb.staged_embedding_model, kb.staged_embedding_revision = model, revision
                kb.migration_phase = "staging"
            elif (kb.staged_embedding_model, kb.staged_embedding_revision) != (model, revision):
                raise ApplicationError("KNOWLEDGE_MIGRATION_MODEL_CHANGED", "暂存库的嵌入模型配置已改变", 409)
            if doc.staged_run_id is not None and doc.staged_sha256 == digest:
                return "indexed"
            work = KnowledgeBuild(
                uuid4(),
                doc.id,
                kb.id,
                kb.workspace_id,
                doc.name,
                object_key,
                digest,
                model,
                revision,
                1,
                shadow=True,
            )
        async with asyncio.timeout(BUILD_TIMEOUT_SECONDS):
            return "indexed" if await self._build(work) else "source_changed"

    async def _record_progress(self, work: KnowledgeBuild, progress: float) -> bool:
        """记录原件提取和批次索引进度，仅允许当前租约更新。"""
        if work.shadow:
            return True
        now = datetime.now(UTC)
        async with self.factory.begin() as session:
            updated = await session.scalar(
                update(KnowledgeDocument)
                .where(
                    KnowledgeDocument.id == work.document_id,
                    KnowledgeDocument.pending_run_id == work.id,
                    KnowledgeDocument.status == "parsing",
                    KnowledgeDocument.index_lease_until > now,
                )
                .values(progress=progress, index_lease_until=now + timedelta(seconds=LEASE_SECONDS))
                .returning(KnowledgeDocument.id)
            )
        return updated is not None

    async def _review_session(self, work: KnowledgeBuild) -> ReviewSession:
        """同一文档只保留一份可恢复转录，不复用别的库、版本或原件。"""
        async with self.factory() as session:
            previous = await session.scalar(
                select(KnowledgeIndexRun).where(
                    KnowledgeIndexRun.document_id == work.document_id,
                    KnowledgeIndexRun.kb_id == work.kb_id,
                    KnowledgeIndexRun.workspace_id == work.workspace_id,
                    KnowledgeIndexRun.id != work.id,
                    KnowledgeIndexRun.details["visual_resume"]["digest"].as_string() == work.digest,
                ).order_by(KnowledgeIndexRun.started_at.desc()).limit(1)
            )
            previous_id = previous.id if previous else None
            record = (previous.details or {}).get("visual_resume") if previous else None
            cache = record.get("items") if isinstance(record, dict) else None
        loop = asyncio.get_running_loop()

        def checkpoint(done: int, total: int, items: dict[str, object]) -> None:
            """解析线程只等待本批提交，不跨线程或跨批次复用数据库会话。"""
            nonlocal previous_id
            saved = asyncio.run_coroutine_threadsafe(
                self._save_review(work, previous_id, done, total, dict(items)), loop,
            )
            try:
                saved.result(timeout=_CHECKPOINT_SECONDS)
            except TimeoutError as exc:
                saved.cancel()
                raise ApplicationError("REVIEW_WRITE_TIMEOUT", "视觉复核进度写入超时", 503) from exc
            previous_id = None

        return ReviewSession(cache if isinstance(cache, dict) else {}, checkpoint)

    async def _save_review(
        self, work: KnowledgeBuild, previous_id: UUID | None, done: int, total: int, items: dict[str, object],
    ) -> None:
        """只有租约仍有效的工作进程才能续期和提交，原有活动索引保持不变。"""
        async with self.factory.begin() as session:
            doc = await session.get(KnowledgeDocument, work.document_id, with_for_update=True)
            run = await session.get(KnowledgeIndexRun, work.id, with_for_update=True)
            now = datetime.now(UTC)
            if (
                not doc or doc.status != "parsing" or doc.pending_run_id != work.id or doc.sha256 != work.digest
                or doc.index_lease_until is None or doc.index_lease_until <= now
                or not run or run.status != "running" or run.document_id != doc.id
            ):
                raise ApplicationError("REVIEW_LEASE_LOST", "已停止过期的视觉复核任务", 409)
            doc.index_lease_until = now + timedelta(seconds=LEASE_SECONDS)
            doc.progress = ORIGINAL_READ_PROGRESS + (TEXT_EXTRACTED_PROGRESS - ORIGINAL_READ_PROGRESS) * done / total
            doc.updated_at = now
            run.details = {**(run.details or {}), "visual_resume": {
                "digest": work.digest, "items": items, "done": done, "total": total,
            }}
            if previous_id:
                previous = await session.get(KnowledgeIndexRun, previous_id, with_for_update=True)
                if previous and previous.document_id == doc.id and previous.details:
                    previous.details = {k: v for k, v in previous.details.items() if k != "visual_resume"}

    async def _build(self, work: KnowledgeBuild) -> bool:
        """预备本次片段和向量，通过条件更新激活完整运行。"""
        data = await self.objects.read(work.object_key, max_bytes=self.settings.knowledge_max_file_bytes)
        if hashlib.sha256(data).hexdigest() != work.digest:
            raise ApplicationError("KNOWLEDGE_FILE_CORRUPT", "文件校验失败", 502)
        if not await self._record_progress(work, ORIGINAL_READ_PROGRESS):
            return False
        embedding = await self.embedding_profiles.resolve(work.model, work.revision)
        await self.provider_health.preflight(embedding.url, embedding.api_key, "向量模型")
        started = perf_counter()
        precise = work.image_policy and work.image_policy.mode == "precise" and not work.shadow
        reviews = await self._review_session(work) if precise else None
        document_ir = DocumentIR() if work.chunk_options and work.chunk_options.token_target else None
        chunks = await self.parse_content(
            data, work.filename, work.max_chunk_characters, work.overlap_characters, work.structure_enabled,
            work.parent_characters, work.visual_service_url, work.image_policy, reviews=reviews,
            chunk_options=work.chunk_options, document_ir=document_ir,
        )
        parse_seconds = perf_counter() - started
        if not chunks:
            raise ApplicationError("KNOWLEDGE_NO_TEXT", "文件中没有可检索正文", 422)
        if not await self._record_progress(work, TEXT_EXTRACTED_PROGRESS):
            return False
        return await self._index(work, chunks, parse_seconds, document_ir)

    async def parse_content(
        self, data: bytes, filename: str, size: int, overlap: int, structured: bool,
        parent_limit: int, visual_url: str | None, policy: ImagePolicy | None, *, reviews: ReviewSession | None = None,
        chunk_options: ChunkOptions | None = None,
        document_ir: DocumentIR | None = None,
    ) -> list[ParsedKnowledgeChunk]:
        """试解析和正式任务共用同一个解析器。"""
        if reviews is None and policy and policy.mode in {"smart", "custom", "precise"}:
            # 原生异步任务取消后，复核线程通过同一个事件停止发起新请求。
            reviews = ReviewSession()
        try:
            filename, data = await convert_legacy_office(self.settings.knowledge_preview_spool, filename, data)
        except ValueError as exc:
            raise KnowledgeParsingError(str(exc)) from exc
        runtime = None
        if policy and policy.mode != "basic":
            config = ConfigService(self.factory, self.settings)
            runtime = ImageRuntime(policy=policy)
            for role, label in (("ocr", "文档识别"), ("vision", "视觉"), ("multimodal", "多模态")):
                identifier = getattr(policy, role)
                if not identifier:
                    continue
                try:
                    setattr(runtime, role, await config.image_connection(identifier, role))
                except ApplicationError as exc:
                    if policy.mode != "smart":
                        raise
                    # 只跳过无授权的连接，保留正文、本地 OCR 和其他已授权的增强能力。
                    runtime.auth_warning += f"{label}已跳过（{exc.code}）{exc}。"

            if filename.lower().endswith((".pdf", ".docx")):
                for role in ("multimodal", "vision", "ocr"):
                    media = getattr(runtime, role)
                    if not media:
                        continue
                    try:
                        await self.provider_health.preflight(media.url, media.api_key, media.kind + "模型")
                    except ApplicationError as exc:
                        if policy.mode == "deep" and media is runtime.choose("", True):
                            raise
                        runtime.auth_warning += f"{media.kind}已跳过（{exc.code}）{exc}。"
                        setattr(runtime, role, None)
        try:
            return await asyncio.to_thread(
                parse_knowledge_document,
                filename,
                data,
                structured=structured,
                parent_limit=parent_limit,
                tesseract_command=self.settings.knowledge_tesseract_command or None,
                pdftoppm_command=self.settings.knowledge_pdftoppm_command or None,
                ocr_language=self.settings.knowledge_ocr_language,
                visual_service_url=visual_url,
                image_runtime=runtime,
                max_chunk_characters=size,
                long_span_overlap_characters=overlap,
                reviews=reviews, chunk_options=chunk_options,
                capture_fulltext=True,
                document_ir=document_ir or (DocumentIR() if chunk_options and chunk_options.token_target else None),
            )
        finally:
            # asyncio 取消等待并不会终止工作线程，显式阻止超时任务继续外发下一批。
            if reviews:
                reviews.cancelled.set()

    async def _index(self, work: KnowledgeBuild, chunks: list[ParsedKnowledgeChunk], parse_seconds: float,
                     document_ir: DocumentIR | None = None) -> bool:
        """验证候选批次完整后才能切换活动索引。"""
        started = perf_counter()
        embedding = await self.embedding_profiles.resolve(work.model, work.revision)
        collection = self.vectors.collection(work.model, work.revision, dimensions=embedding.dimensions)
        await self.vectors.ensure_collection(collection, dimensions=embedding.dimensions)
        batch_size = self.settings.knowledge_embedding_batch_size
        for start in range(0, len(chunks), batch_size):
            batch = chunks[start : start + batch_size]
            derived = [
                index_text(chunk.text, chunk.positions, limit=work.max_chunk_characters) for chunk in batch
            ]
            vectors = await self.vectors.embed(embedding, derived)
            ids = [uuid5(work.id, str(i)) for i in range(start, start + len(batch))]
            async with self.factory.begin() as session:
                doc = await session.get(KnowledgeDocument, work.document_id, with_for_update=True)
                if doc is None or doc.sha256 != work.digest or doc.status in {"deleting", "delete_failed"}:
                    return False
                if not work.shadow and (doc.pending_run_id != work.id or doc.status != "parsing"):
                    return False
                session.add_all(
                    [
                        KnowledgeIndexedChunk(
                            id=chunk_id,
                            document_id=work.document_id,
                            workspace_id=work.workspace_id,
                            run_id=work.id,
                            ordinal=ordinal,
                            content=chunk.text,
                            positions=index_positions(chunk.positions, chunk.text, search),
                            identifier_terms=index_terms(search),
                        )
                        for ordinal, (chunk_id, chunk, search) in enumerate(
                            zip(ids, batch, derived, strict=True), start
                        )
                    ]
                )
            await self.vectors.upsert(
                collection,
                [
                    {
                        "id": str(chunk_id),
                        "vector": vector,
                        "payload": {
                            "workspace_id": str(work.workspace_id),
                            "kb_id": str(work.kb_id),
                            "document_id": str(work.document_id),
                            "run_id": str(work.id),
                        },
                    }
                    for chunk_id, vector in zip(ids, vectors, strict=True)
                ],
            )
            fraction = (start + len(batch)) / len(chunks)
            progress = TEXT_EXTRACTED_PROGRESS + (VECTORS_WRITTEN_PROGRESS - TEXT_EXTRACTED_PROGRESS) * fraction
            if not await self._record_progress(work, progress):
                return False
        if await self.vectors.count_run(collection, work.id) != len(chunks):
            raise ApplicationError("KNOWLEDGE_VECTOR_COUNT", "向量数量校验未通过，未切换索引", 502)
        async with self.factory.begin() as session:
            if work.shadow:
                kb = await session.get(KnowledgeBase, work.kb_id, with_for_update=True)
                if kb is None or kb.backend != "ragflow" or kb.migration_phase != "staging":
                    return False
            doc = await session.get(KnowledgeDocument, work.document_id, with_for_update=True)
            now = datetime.now(UTC)
            if work.shadow:
                if doc is None or doc.sha256 != work.digest or doc.status in {"deleting", "delete_failed"}:
                    return False
                doc.staged_run_id = work.id
                doc.staged_sha256 = work.digest
                doc.staged_chunk_count = len(chunks)
                return True
            if (
                doc is None
                or doc.pending_run_id != work.id
                or doc.status != "parsing"
                or doc.index_lease_until is None
                or doc.index_lease_until <= now
            ):
                return False
            doc.active_run_id = work.id
            doc.pending_run_id = None
            doc.index_lease_until = None
            doc.status = "ready"
            if doc.is_current and doc.version_root_id is None and doc.published_at is None:
                doc.published_at = now
            doc.progress = 1
            doc.chunk_count = len(chunks)
            doc.error_code = None
            doc.error_message = None
            doc.updated_at = now
            run = await session.get(KnowledgeIndexRun, work.id)
            if run:
                if document_ir is not None:
                    run.document_ir = document_ir.model_dump(mode="json")
                review = any("�" in c.text or any(isinstance(p, dict) and isinstance(p.get("confidence"), (int, float))
                             and p["confidence"] < 0.65 for p in c.positions) for c in chunks)
                first = chunks[0].positions[0] if chunks[0].positions else {}
                review = review or (isinstance(first, dict) and first.get("visual_fallback") is True)
                run.details = {**(run.details or {}), "outline": outline(chunks), "review": review,
                               "parse_seconds": round(parse_seconds, 2),
                               "index_seconds": round(perf_counter() - started, 2)}
                run.status = "succeeded"
                run.chunk_count = len(chunks)
                run.finished_at = now
            return True

    async def _mark_failure(self, work: KnowledgeBuild, code: str, message: str, retry: bool) -> None:
        """把失败反馈写入当前文档，避免过期运行覆盖接管者。"""
        async with self.factory.begin() as session:
            doc = await session.get(KnowledgeDocument, work.document_id, with_for_update=True)
            if doc is None or doc.pending_run_id != work.id or doc.status != "parsing":
                return
            now = datetime.now(UTC)
            doc.updated_at = now
            doc.error_code = code
            doc.error_message = message
            run = await session.get(KnowledgeIndexRun, work.id)
            if run:
                run.status = "failed"
                run.error_code = code
                run.finished_at = now
            if retry and work.attempt < MAX_ATTEMPTS:
                doc.index_lease_until = now + timedelta(seconds=10 * work.attempt)
            else:
                doc.status = "failed"
                doc.index_lease_until = None
                doc.pending_run_id = None

    async def process_next(self) -> bool:
        """处理一份文档，供独立处理进程和验收脚本调用。"""
        work = await self._claim()
        if work is None:
            rebuild = await self._claim_vector_rebuild()
            if rebuild is not None:
                try:
                    async with asyncio.timeout(BUILD_TIMEOUT_SECONDS):
                        await self._build_vector_rebuild(rebuild)
                except ApplicationError as exc:
                    await self._fail_vector_rebuild(rebuild, exc.code)
                except Exception:
                    logger.exception("knowledge_vector_rebuild_failed", extra={"job_id": str(rebuild.job_id)})
                    await self._fail_vector_rebuild(rebuild, "KNOWLEDGE_VECTOR_REBUILD_FAILED")
                return True
            return await self._reconcile_upload()
        try:
            precise = work.image_policy and work.image_policy.mode == "precise"
            async with asyncio.timeout(_PRECISE_TIMEOUT_SECONDS if precise else BUILD_TIMEOUT_SECONDS):
                await self._build(work)
        except KnowledgeParsingError as exc:
            await self._mark_failure(work, "KNOWLEDGE_PARSE_FAILED", str(exc)[:500], False)
        except ApplicationError as exc:
            await self._mark_failure(work, exc.code, str(exc)[:500], exc.status_code >= 500)
        except (KnowledgeObjectError, TimeoutError):
            await self._mark_failure(work, "KNOWLEDGE_INDEX_RETRY", "读取原件或建立索引失败", True)
        except Exception:
            logger.exception("knowledge_build_failed", extra={"document_id": str(work.document_id)})
            await self._mark_failure(work, "KNOWLEDGE_INDEX_FAILED", "建立索引失败", True)
        return True

    async def _claim_vector_rebuild(self) -> VectorRebuildWork | None:
        """领取一个候选文件并设置租约，进程崩溃后允许重新处理。"""
        now = datetime.now(UTC)
        async with self.factory.begin() as session:
            row = (await session.execute(
                select(KnowledgeVectorRebuildItem, KnowledgeVectorRebuildJob)
                .join(KnowledgeVectorRebuildJob, KnowledgeVectorRebuildJob.id == KnowledgeVectorRebuildItem.job_id)
                .where(
                    KnowledgeVectorRebuildJob.status.in_(("queued", "building")),
                    or_(
                        KnowledgeVectorRebuildItem.status == "queued",
                        (KnowledgeVectorRebuildItem.status == "building")
                        & (KnowledgeVectorRebuildItem.lease_until <= now),
                    ),
                )
                .order_by(KnowledgeVectorRebuildItem.created_at, KnowledgeVectorRebuildItem.id)
                .limit(1)
                .with_for_update(of=KnowledgeVectorRebuildItem, skip_locked=True)
            )).first()
            if row is None:
                return None
            item, job = row
            item.status = "building"
            item.lease_until = now + timedelta(seconds=LEASE_SECONDS)
            item.started_at = item.started_at or now
            job.status = "building"
            job.started_at = job.started_at or now
            kb = await session.get(KnowledgeBase, job.kb_id, with_for_update=True)
            if kb is None or kb.vector_rebuild_status not in {"queued", "building"}:
                item.status = "failed"
                item.error_code = "KNOWLEDGE_VECTOR_REBUILD_STATE"
                item.finished_at = now
                return None
            kb.vector_rebuild_status = "building"
            return VectorRebuildWork(
                item.id, job.id, job.kb_id, job.workspace_id, item.document_id, item.source_run_id,
                item.source_sha256, item.expected_chunk_count, job.target_model, job.target_revision,
                job.target_dimensions,
            )

    async def _build_vector_rebuild(self, work: VectorRebuildWork) -> None:
        """从旧运行保存的正文重建候选向量，不重新解析原始文件。"""
        embedding = await self.embedding_profiles.resolve(work.model, work.revision)
        if embedding.dimensions != work.dimensions:
            raise ApplicationError("KNOWLEDGE_VECTOR_REBUILD_PROFILE_CHANGED", "目标模型维度与任务快照不一致", 409)
        async with self.factory() as session:
            doc = await session.get(KnowledgeDocument, work.document_id)
            if doc is None or doc.active_run_id != work.source_run_id or doc.sha256 != work.source_sha256:
                raise ApplicationError("KNOWLEDGE_VECTOR_REBUILD_SOURCE_CHANGED", "重建期间源文件或活动索引已变化", 409)
            source_run = await session.get(KnowledgeIndexRun, work.source_run_id)
            if source_run is None:
                raise ApplicationError("KNOWLEDGE_VECTOR_REBUILD_SOURCE_INVALID", "源索引运行记录不存在", 409)
            source_ir = await session.scalar(select(KnowledgeIndexRun.document_ir).where(
                KnowledgeIndexRun.id == source_run.id))
            chunks = list(await session.scalars(
                select(KnowledgeIndexedChunk)
                .where(KnowledgeIndexedChunk.document_id == doc.id, KnowledgeIndexedChunk.run_id == work.source_run_id)
                .order_by(KnowledgeIndexedChunk.ordinal)
            ))
        if len(chunks) != work.expected_chunk_count or not chunks:
            raise ApplicationError("KNOWLEDGE_VECTOR_REBUILD_SOURCE_INVALID", "源分块数量与活动索引记录不一致", 409)
        run_id = uuid4()
        collection = self.vectors.collection(work.model, work.revision, dimensions=embedding.dimensions)
        await self.vectors.ensure_collection(collection, dimensions=embedding.dimensions)
        async with self.factory.begin() as session:
            session.add(KnowledgeIndexRun(
                id=run_id, workspace_id=work.workspace_id, kb_id=work.kb_id, document_id=work.document_id,
                attempt=1, status="building", max_chunk_characters=source_run.max_chunk_characters,
                overlap_characters=source_run.overlap_characters,
                details={**{k: v for k, v in (source_run.details or {}).items() if k != "visual_resume"},
                         "rebuild": True},
                document_ir=source_ir,
                visual_service_url=source_run.visual_service_url, visual_model=source_run.visual_model,
                visual_revision=source_run.visual_revision,
                embedding_model=work.model, embedding_revision=work.revision,
            ))
            await session.flush()
            item = await session.get(KnowledgeVectorRebuildItem, work.item_id, with_for_update=True)
            if item is None or item.status != "building":
                return
            item.target_run_id = run_id
            source_limit = source_run.max_chunk_characters
        batch_size = self.settings.knowledge_embedding_batch_size
        for start in range(0, len(chunks), batch_size):
            batch = chunks[start : start + batch_size]
            derived = [index_text(chunk.content, chunk.positions, limit=source_limit) for chunk in batch]
            vectors = await self.vectors.embed(embedding, derived)
            ids = [uuid5(run_id, str(chunk.ordinal)) for chunk in batch]
            async with self.factory.begin() as session:
                doc = await session.get(KnowledgeDocument, work.document_id, with_for_update=True)
                item = await session.get(KnowledgeVectorRebuildItem, work.item_id, with_for_update=True)
                if doc is None or doc.active_run_id != work.source_run_id or doc.sha256 != work.source_sha256:
                    raise ApplicationError("KNOWLEDGE_VECTOR_REBUILD_SOURCE_CHANGED", "源文档已变化", 409)
                if item is None or item.status != "building" or item.target_run_id != run_id:
                    return
                session.add_all([
                    KnowledgeIndexedChunk(
                        id=chunk_id, document_id=work.document_id, workspace_id=work.workspace_id,
                        run_id=run_id, ordinal=source.ordinal, content=source.content,
                        positions=index_positions(source.positions, source.content, search),
                        identifier_terms=index_terms(search),
                    )
                    for chunk_id, source, search in zip(ids, batch, derived, strict=True)
                ])
            await self.vectors.upsert(collection, [
                {
                    "id": str(chunk_id), "vector": vector,
                    "payload": {
                        "workspace_id": str(work.workspace_id), "kb_id": str(work.kb_id),
                        "document_id": str(work.document_id), "run_id": str(run_id),
                    },
                }
                for chunk_id, vector in zip(ids, vectors, strict=True)
            ])
        sql_count = 0
        async with self.factory() as session:
            sql_count = int(await session.scalar(
                select(func.count(KnowledgeIndexedChunk.id)).where(KnowledgeIndexedChunk.run_id == run_id)
            ) or 0)
        vector_count = await self.vectors.count_run(collection, run_id)
        if sql_count != work.expected_chunk_count or vector_count != work.expected_chunk_count:
            raise ApplicationError("KNOWLEDGE_VECTOR_REBUILD_COUNT_MISMATCH", "候选索引分块或向量点数校验失败", 502)
        async with self.factory.begin() as session:
            item = await session.get(KnowledgeVectorRebuildItem, work.item_id, with_for_update=True)
            run = await session.get(KnowledgeIndexRun, run_id)
            if item is None or item.target_run_id != run_id or run is None:
                return
            item.status = "completed"
            item.lease_until = None
            item.finished_at = datetime.now(UTC)
            run.status = "succeeded"
            run.chunk_count = work.expected_chunk_count
            run.finished_at = datetime.now(UTC)
        await self._complete_vector_rebuild_if_ready(work.job_id)

    async def _complete_vector_rebuild_if_ready(self, job_id: UUID) -> None:
        """全库候选索引计数与源快照一致后，一次事务切换模型和活动运行。"""
        async with self.factory.begin() as session:
            job = await session.get(KnowledgeVectorRebuildJob, job_id, with_for_update=True)
            if job is None or job.status in {"failed", "completed"}:
                return
            items = list(await session.scalars(
                select(KnowledgeVectorRebuildItem).where(KnowledgeVectorRebuildItem.job_id == job.id)
                .order_by(KnowledgeVectorRebuildItem.document_id).with_for_update()
            ))
            if any(item.status != "completed" for item in items):
                job.completed_items = sum(item.status == "completed" for item in items)
                return
            job.status = "validating"
            kb = await session.get(KnowledgeBase, job.kb_id, with_for_update=True)
            docs = list(await session.scalars(
                select(KnowledgeDocument).where(
                    KnowledgeDocument.kb_id == job.kb_id,
                    KnowledgeDocument.is_current.is_(True),
                    KnowledgeDocument.status.not_in(("deleting", "delete_failed")),
                ).with_for_update()
            ))
            expected_ids = {item.document_id for item in items}
            actual_ids = {doc.id for doc in docs}
            if kb is None or actual_ids != expected_ids or any(
                item.document_id not in {doc.id for doc in docs}
                or next(doc for doc in docs if doc.id == item.document_id).active_run_id != item.source_run_id
                or next(doc for doc in docs if doc.id == item.document_id).sha256 != item.source_sha256
                for item in items
            ):
                job.status = "failed"
                job.error_code = "KNOWLEDGE_VECTOR_REBUILD_SOURCE_CHANGED"
                job.finished_at = datetime.now(UTC)
                if kb:
                    kb.vector_rebuild_status = "failed"
                return
            for item in items:
                doc = next(doc for doc in docs if doc.id == item.document_id)
                doc.active_run_id = item.target_run_id
            kb.embedding_model, kb.embedding_revision = job.target_model, job.target_revision
            kb.vector_rebuild_status = "completed"
            job.completed_items = len(items)
            job.failed_items = 0
            job.status = "completed"
            job.finished_at = datetime.now(UTC)

    async def _fail_vector_rebuild(self, work: VectorRebuildWork, code: str) -> None:
        """记录候选失败并保留原模型与活动运行供问答继续使用。"""
        async with self.factory.begin() as session:
            item = await session.get(KnowledgeVectorRebuildItem, work.item_id, with_for_update=True)
            job = await session.get(KnowledgeVectorRebuildJob, work.job_id, with_for_update=True)
            kb = await session.get(KnowledgeBase, work.kb_id, with_for_update=True)
            if item is None or job is None or job.status == "completed":
                return
            now = datetime.now(UTC)
            item.status = "failed"
            item.error_code = code
            item.lease_until = None
            item.finished_at = now
            job.status = "failed"
            job.error_code = code
            job.failed_items = int(await session.scalar(
                select(func.count(KnowledgeVectorRebuildItem.id)).where(
                    KnowledgeVectorRebuildItem.job_id == job.id,
                    KnowledgeVectorRebuildItem.status == "failed",
                )
            ) or 0)
            job.completed_items = int(await session.scalar(
                select(func.count(KnowledgeVectorRebuildItem.id)).where(
                    KnowledgeVectorRebuildItem.job_id == job.id,
                    KnowledgeVectorRebuildItem.status == "completed",
                )
            ) or 0)
            job.finished_at = now
            if kb:
                kb.vector_rebuild_status = "failed"

    async def _reconcile_upload(self) -> bool:
        """恢复原件已写入、入队事务未完成的上传。"""
        cutoff = datetime.now(UTC) - timedelta(seconds=UPLOAD_RECONCILIATION_SECONDS)
        async with self.factory() as session:
            row = (
                await session.execute(
                    select(
                        KnowledgeDocument.id,
                        KnowledgeDocument.object_key,
                        KnowledgeDocument.sha256,
                        KnowledgeDocument.size,
                    )
                    .join(KnowledgeBase, KnowledgeBase.id == KnowledgeDocument.kb_id)
                    .where(
                        KnowledgeBase.backend == "native",
                        KnowledgeBase.status == "ready",
                        KnowledgeDocument.status == "uploading",
                        KnowledgeDocument.object_key.is_not(None),
                        KnowledgeDocument.updated_at <= cutoff,
                    )
                    .order_by(KnowledgeDocument.updated_at)
                    .limit(1)
                )
            ).first()
        if row is None or row.object_key is None:
            return False
        matches = False
        try:
            head = await self.objects.head(row.object_key)
            matches = head.content_length == row.size and head.sha256 == row.sha256
        except KnowledgeObjectNotFound:
            pass
        async with self.factory.begin() as session:
            await complete_native_upload(session, row.id, matches, cutoff=cutoff)
        return True

    async def work_forever(self) -> None:
        """轮询 PostgreSQL 任务，数据库重启后自动继续。"""
        async with asyncio.TaskGroup() as group:
            group.create_task(self._index_forever())
            if self.settings.knowledge_preview_spool is not None:
                previews = KnowledgePreviews(
                    self.factory,
                    self.objects,
                    self.settings.knowledge_preview_spool,
                    self.settings.knowledge_max_file_bytes,
                )
                group.create_task(previews.work_forever())

    async def _index_forever(self) -> None:
        """索引队列与预览队列独立推进。"""
        while True:
            try:
                if await self.process_next():
                    continue
            except Exception:
                logger.exception("knowledge_worker_poll_failed")
            await asyncio.sleep(POLL_SECONDS)

    async def search(
        self,
        scope: ResourceScope,
        bases: list[KnowledgeBase],
        query: str,
        top_k: int,
        threshold: float,
        readable: ColumnElement[bool],
        check_member: Callable[[AsyncSession, ResourceScope], Awaitable[str]],
        *,
        shadow: bool = False,
    ) -> list[KnowledgeChunk]:
        """Qdrant 只查询当前有权的运行，读取正文时再查数据库。"""
        base_ids = [kb.id for kb in bases]
        if not base_ids:
            return []
        run_column = KnowledgeDocument.staged_run_id if shadow else KnowledgeDocument.active_run_id
        model_column = KnowledgeBase.staged_embedding_model if shadow else KnowledgeBase.embedding_model
        revision_column = KnowledgeBase.staged_embedding_revision if shadow else KnowledgeBase.embedding_revision
        scope_filters: tuple[ColumnElement[bool], ...] = (
            KnowledgeBase.id.in_(base_ids),
            KnowledgeBase.workspace_id == scope.workspace_id,
            KnowledgeBase.status == "ready",
            KnowledgeDocument.workspace_id == scope.workspace_id,
            library_visible(scope.user_id),
            KnowledgeDocument.status.not_in(("deleting", "delete_failed")),
            readable,
            KnowledgeDocument.is_current.is_(True),
            or_(KnowledgeBase.control_kind.is_(None), KnowledgeDocument.published_at.is_not(None)),
            KnowledgeBase.backend == ("ragflow" if shadow else "native"),
        )
        if shadow:
            scope_filters += (KnowledgeDocument.staged_sha256 == KnowledgeDocument.sha256,)
        else:
            scope_filters += (
                or_(KnowledgeBase.migration_phase.is_(None), KnowledgeBase.migration_phase != REPLAY_LEGACY_PHASE),
            )
        async with self.factory() as session:
            await check_member(session, scope)
            rows = (
                await session.execute(
                    select(run_column, model_column, revision_column)
                    .join(KnowledgeBase, KnowledgeBase.id == KnowledgeDocument.kb_id)
                    .where(*scope_filters, run_column.is_not(None))
                )
            ).all()
        groups: dict[tuple[str, str], list[UUID]] = {}
        for run, model, revision in rows:
            if run is not None and model and revision is not None:
                groups.setdefault((model, revision), []).append(run)
        candidates: dict[UUID, tuple[float, float | None]] = {}
        recall_limit = min(_MAX_RECALL_CANDIDATES, max(_MIN_RECALL_CANDIDATES, top_k * 4))
        dense_queries: list[tuple[str, list[float], list[UUID]]] = []
        for (model, revision), runs in groups.items():
            embedding = await self.embedding_profiles.resolve(model, revision)
            vector = (await self.vectors.embed(embedding, [query]))[0]
            collection = self.vectors.collection(model, revision, dimensions=embedding.dimensions)
            dense_queries.append((collection, vector, runs))
            hits = []
            for offset in range(0, len(runs), RUN_QUERY_BATCH_SIZE):
                hits.extend(
                    await self.vectors.query(
                        collection,
                        vector,
                        scope.workspace_id,
                        runs[offset : offset + RUN_QUERY_BATCH_SIZE],
                        recall_limit,
                    )
                )
            for rank, hit in enumerate(sorted(hits, key=lambda item: item.score, reverse=True)):
                if hit.score >= threshold:
                    candidates[hit.chunk_id] = (1 / (RRF_OFFSET + rank + 1), hit.score)
        async with self.factory() as session:
            await check_member(session, scope)
            scoped_chunks = (
                select(KnowledgeIndexedChunk, KnowledgeDocument)
                .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeIndexedChunk.document_id)
                .join(KnowledgeBase, KnowledgeBase.id == KnowledgeDocument.kb_id)
                .where(
                    *scope_filters,
                    KnowledgeIndexedChunk.workspace_id == scope.workspace_id,
                    KnowledgeIndexedChunk.run_id == run_column,
                )
            )
            words = query_terms(query)
            topic = overview_topic(query)
            anchors = [] if topic else chinese_anchors(query)
            partial_ids: set[UUID] = set()
            if words:
                # 参数绑定及转义保证文件名中的下划线只匹配其本身。
                content = func.lower(func.coalesce(
                    KnowledgeIndexedChunk.positions[0]["index_text"].as_string(), KnowledgeIndexedChunk.content,
                ))
                name = func.lower(KnowledgeDocument.name)
                if topic:
                    # OCR 常将年份和中文标题分开，题名查询两端必须采用一致的空格规则。
                    content = func.replace(content, " ", "")
                    name = func.replace(name, " ", "")
                    words = [topic.lower().replace(" ", "")]
                matches = [content.contains(word, autoescape=True) for word in words]
                names = [name.contains(word, autoescape=True) for word in words]
                if len(anchors) >= _MIN_QUESTION_PAIRS and len(words) > 1:
                    # 长问句提到文件名，并不意味着其封面或目录能回答问题。仅题名检索仍保留原逻辑。
                    matches = [and_(match, ~title) for match, title in zip(matches, names, strict=True)]
                    names = []
                strength: ColumnElement[int] = case((matches[0], 1), else_=0)
                for term in matches[1:] + names:
                    strength = strength + case((term, 1), else_=0)
                # 目录和正文可能出现完全相同的题名，同分时优先选择对应章节。
                section = func.lower(KnowledgeIndexedChunk.positions[0]["section"].as_string())
                section_hit = or_(*(section.contains(word, autoescape=True) for word in words))
                lexical = await session.scalars(
                    scoped_chunks.with_only_columns(KnowledgeIndexedChunk.id)
                    .where(or_(*matches, *names))
                    .order_by(strength.desc(), case((section_hit, 1), else_=0).desc(),
                              KnowledgeIndexedChunk.ordinal, KnowledgeIndexedChunk.id)
                    .limit(recall_limit)
                )
                for rank, item_id in enumerate(lexical):
                    weight, similarity = candidates.get(item_id, (0.0, None))
                    candidates[item_id] = (weight + 1 / (RRF_OFFSET + rank + 1), similarity)
            if len(anchors) >= _MIN_QUESTION_PAIRS:
                # 中文长问句很少逐字出现在资料里。先按可读范围筛选，再让多处连续匹配补足向量召回。
                signals = [KnowledgeIndexedChunk.identifier_terms.contains([pair]) for pair in anchors]
                strength = case((signals[0], 1), else_=0)
                for hit_term in signals[1:]:
                    strength = strength + case((hit_term, 1), else_=0)
                matched = await session.execute(
                    scoped_chunks.with_only_columns(KnowledgeIndexedChunk.id, strength.label("shared_pairs"))
                    .where(or_(*signals))
                    .order_by(strength.desc(), KnowledgeIndexedChunk.ordinal, KnowledgeIndexedChunk.id)
                    .limit(recall_limit)
                )
                for rank, (exact_id, shared) in enumerate(matched):
                    if shared < _MIN_SHARED_PAIRS:
                        break
                    weight, similarity = candidates.get(exact_id, (0.0, None))
                    # 足够多的不同短语提供一项独立信号；问句覆盖度只用于该信号内部的加权。
                    if exact_id not in candidates:
                        partial_ids.add(exact_id)
                    votes = 1 + shared / len(anchors)
                    candidates[exact_id] = (weight + votes / (RRF_OFFSET + rank + 1), similarity)
            terms = identifier_terms(query)[:8]
            if terms:
                exact_ids = await session.scalars(
                    scoped_chunks.with_only_columns(KnowledgeIndexedChunk.id)
                    .where(or_(*(KnowledgeIndexedChunk.identifier_terms.contains([term]) for term in terms)))
                    .order_by(KnowledgeIndexedChunk.id)
                    .limit(recall_limit)
                )
                for rank, exact_id in enumerate(exact_ids):
                    partial_ids.discard(exact_id)
                    weight, similarity = candidates.get(exact_id, (0.0, None))
                    candidates[exact_id] = (weight + 1 / (RRF_OFFSET + rank + 1), similarity)
            if not candidates:
                return []
            sources = (await session.execute(scoped_chunks.where(KnowledgeIndexedChunk.id.in_(candidates)))).all()
            overview = bool(topic or re.search(r"总结|摘要|概括|讲了|说了|主要内容|全文|综述", query))
            scores_by_id: dict[UUID, tuple[float, float]] = {}
            if overview:
                # 概览沿用目录和文档级排序，避免少量正文词命中压过整个报告。
                ranked = sorted(sources, key=lambda row: (
                    -candidates[row[0].id][0] * evidence_weight(query, row[0].positions, row[0].content),
                    row[0].ordinal, row[0].id,
                ))
            else:
                # 只给已通过数据库权限筛选的词项候选补算真实余弦，不能把词项命中当作向量得分。
                semantic: dict[UUID, float] = {item_id: score for item_id, (_, score) in candidates.items()
                                               if score is not None}
                for collection, vector, runs in dense_queries:
                    matched_runs = set(runs)
                    missing = [(chunk.id, chunk.run_id) for chunk, _ in sources
                               if chunk.run_id in matched_runs and chunk.id not in semantic]
                    if missing:
                        missing_runs = list(dict.fromkeys(run_id for _, run_id in missing))
                        for offset in range(0, len(missing_runs), RUN_QUERY_BATCH_SIZE):
                            run_batch = missing_runs[offset:offset + RUN_QUERY_BATCH_SIZE]
                            batch_set = set(run_batch)
                            missing_ids = {chunk_id for chunk_id, run_id in missing if run_id in batch_set}
                            for hit in await self.vectors.query(
                                collection, vector, scope.workspace_id, run_batch, len(missing_ids),
                                candidate_ids=list(missing_ids),
                            ):
                                if hit.chunk_id in missing_ids:
                                    semantic[hit.chunk_id] = hit.score
                texts = [reading_text(chunk.content, chunk.positions) for chunk, _ in sources]
                scores = hybrid_scores(
                    query, texts, [semantic.get(chunk.id) for chunk, _ in sources],
                    [candidates[chunk.id][0] for chunk, _ in sources],
                    [evidence_weight(query, chunk.positions, chunk.content) for chunk, _ in sources],
                )
                scores_by_id = {chunk.id: (score.combined, score.lexical)
                                for (chunk, _), score in zip(sources, scores, strict=True)}
                exact = set(terms)
                ranked = sorted(sources, key=lambda row: (
                    -int(bool(exact) and exact.issubset(identifier_terms(row[0].content))),
                    -scores_by_id[row[0].id][0], row[0].ordinal, row[0].id,
                ))
            results: list[KnowledgeChunk] = []
            seen: set[tuple[UUID, str, tuple[str, int] | None]] = set()
            for chunk, doc in ranked:
                first = chunk.positions[0] if chunk.positions else {}
                parent = first.get("parent_id") if isinstance(first, dict) else None
                diagram = None if overview else flow_scope(first)
                figure_id = first.get("figure_id") if isinstance(first, dict) else None
                panel_identity = diagram is not None and isinstance(figure_id, str) and bool(figure_id)
                key = (chunk.run_id, "summary" if overview else "diagram" if panel_identity
                       else str(parent or chunk.id), diagram)
                if key in seen:
                    continue
                seen.add(key)
                related = [chunk]
                if overview:
                    run = await session.get(KnowledgeIndexRun, chunk.run_id)
                    entries = (run.details or {}).get("outline", []) if run else []
                    if not shadow and 0 < doc.chunk_count <= SHORT_OVERVIEW_CHUNKS:
                        # 短报告的目录和要点可能拆成多行，单取父块首行会丢掉其余条目。
                        related = list(await session.scalars(scoped_chunks.where(
                            KnowledgeIndexedChunk.run_id == chunk.run_id,
                        ).order_by(KnowledgeIndexedChunk.ordinal).limit(SHORT_OVERVIEW_CHUNKS)))
                    elif entries:
                        # 均匀选取章节以覆盖末尾，仍从有权限的当前批次读取原始引用。
                        count = min(10, len(entries))
                        indices = [entries[round(i * (len(entries)-1) / max(1, count-1))]["ordinal"]
                                   for i in range(count)]
                        related = list(await session.scalars(scoped_chunks.where(
                            KnowledgeIndexedChunk.run_id == chunk.run_id,
                            KnowledgeIndexedChunk.ordinal.in_([*indices, chunk.ordinal]),
                        ).order_by(KnowledgeIndexedChunk.ordinal)))
                elif panel_identity and diagram:
                    # 同分图的节点、标注、说明和像素连线可能因长度分到不同父块。
                    # 使用同一授权批次、分图标识和邻近原文位置补齐，绝不跨分图合并。
                    related = list(await session.scalars(scoped_chunks.where(
                        KnowledgeIndexedChunk.run_id == chunk.run_id,
                        KnowledgeIndexedChunk.positions[0]["figure_id"].as_string() == figure_id,
                        KnowledgeIndexedChunk.positions[0]["figure_part"].as_integer() == diagram[1],
                        KnowledgeIndexedChunk.ordinal.between(chunk.ordinal - 8, chunk.ordinal + 8),
                    ).order_by(KnowledgeIndexedChunk.ordinal)))
                elif isinstance(parent, int):
                    related = list(await session.scalars(scoped_chunks.where(
                        KnowledgeIndexedChunk.run_id == chunk.run_id,
                        KnowledgeIndexedChunk.positions[0]["parent_id"].as_integer() == parent,
                    ).order_by(KnowledgeIndexedChunk.ordinal)))
                elif first and isinstance(first, dict) and first.get("section"):
                    # 没有父块的旧索引仅补同一节相邻内容，避免越过章节。
                    related = list(await session.scalars(scoped_chunks.where(
                        KnowledgeIndexedChunk.run_id == chunk.run_id,
                        KnowledgeIndexedChunk.ordinal.between(chunk.ordinal-1, chunk.ordinal+1),
                        KnowledgeIndexedChunk.positions[0]["section"].as_string() == first["section"],
                    ).order_by(KnowledgeIndexedChunk.ordinal)))
                if not overview:
                    # 已上线的旧父块可能串入整页流程图。去重和补回上下文必须使用相同边界。
                    related = [
                        item for item in related if flow_scope(item.positions[0] if item.positions else {}) == diagram
                    ]
                if not related:
                    continue
                contents = [reading_text(item.content, item.positions) for item in related]
                if overview:
                    contents = [text[:220] for text in contents]
                positions = [*chunk.positions, *(p for item in related if item.id != chunk.id for p in item.positions)]
                if chunk.id in partial_ids and positions and isinstance(positions[0], dict):
                    positions[0] = {**positions[0], "partial_match": True}
                if chunk.id in scores_by_id and positions and isinstance(positions[0], dict):
                    fused, lexical_score = scores_by_id[chunk.id]
                    positions[0] = {**positions[0], "hybrid_score": round(fused, 6),
                                    "keyword_similarity": round(lexical_score, 6)}
                if positions and isinstance(positions[0], dict) and len(related) > 1:
                    positions[0] = {**positions[0], "context_kind": "outline" if overview else
                                    "parent" if parent or panel_identity else "adjacent", "context_count": len(related),
                                    "matched_ordinal": chunk.ordinal}
                    # 首个位置为检索命中，正文仍按原件排列。历史引用需要知道它在父块中的真实偏移。
                    if not overview:
                        match = next(i for i, item in enumerate(related) if item.id == chunk.id)
                        offset = sum(len(text) + 1 for text in contents[:match])
                        positions[0]["matched_span"] = [offset, offset + len(contents[match])]
                results.append(KnowledgeChunk(
                    content="\n".join(contents), kb_id=doc.kb_id, document_id=doc.id, document_name=doc.name,
                    similarity=candidates[chunk.id][1], positions=retrieval_positions(positions, evidence=True),
                    version_number=doc.version_number,
                    chunk_id=chunk.id, index_run_id=chunk.run_id,
                ))
                if len(results) >= top_k:
                    break
            return results
