"""把已冻结的当前版本安全回放到隔离 RAGFlow 数据集。"""

import hashlib
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import func, select

from app.core.errors import ApplicationError
from app.models.knowledge import KnowledgeBase
from app.services.knowledge_migration import REPLAY_LEGACY_PHASE, ReplayTarget
from app.services.knowledge_native import NativeKnowledge
from app.services.ragflow import DocumentInfo, RagflowClientProtocol, normalize_document_status


class ReplayDocument(BaseModel):
    """回放所需的当前版本原件和解析参数。"""

    id: UUID
    name: str
    object_key: str | None
    sha256: str
    size: int
    mime: str
    restricted: bool
    is_current: bool
    status: str
    parse_config: dict[str, Any]

    @property
    def target_name(self) -> str:
        """通过物理版本 ID 识别上传成功但回执遗失的原件。"""
        return f"ea-{self.id.hex}.{self.name.rsplit('.', 1)[-1].lower()}"


class ReplayManifest(BaseModel):
    """由 PostgreSQL 在同一水位生成的回放快照。"""

    sequence: int
    documents: list[ReplayDocument]


class KnowledgeReplay:
    """核验源与目标，只有完整对账的目标才可临时接管检索。"""

    def __init__(self, native: NativeKnowledge, legacy: RagflowClientProtocol) -> None:
        """使用当前部署的 MinIO 和旧引擎账号。"""
        self.native = native
        self.legacy = legacy

    async def run(self, kb_id: UUID, *, expected_sequence: int | None = None) -> dict[str, object]:
        """暂存目标，或使用显式水位复核并原子切换只读检索。"""
        activate = expected_sequence is not None
        async with self.native.factory.begin() as lock_session:
            locked = await lock_session.scalar(select(func.pg_try_advisory_xact_lock(
                func.hashtextextended(f"knowledge-replay:{kb_id}", 0),
            )))
            if not locked:
                raise ApplicationError("KNOWLEDGE_REPLAY_BUSY", "本库已有回放操作正在进行", 409)
            kb = await lock_session.get(KnowledgeBase, kb_id)
            if kb is None:
                raise ApplicationError("KNOWLEDGE_REPLAY_STATE", "回放知识库不存在", 409)
            original_target = ReplayTarget.model_validate(kb.replay_target) if kb.replay_target else None
            if (activate and kb.migration_phase == REPLAY_LEGACY_PHASE and original_target is not None
                    and original_target.sequence == expected_sequence):
                return {**original_target.model_dump(mode="json"), "ready": True, "active": True}
            manifest = ReplayManifest.model_validate(await self.native.prepare_replay(kb_id, freeze=False))
            if activate and (kb.replay_target is None or manifest.sequence != expected_sequence
                             or kb.replay_target.get("sequence") != expected_sequence):
                raise ApplicationError("KNOWLEDGE_REPLAY_STALE", "水位或目标核验已过期，须重新准备", 409)
            model = kb.legacy_embedding_model
            if not model and kb.ragflow_dataset_id:
                model = await self.legacy.dataset_embedding_model(kb.ragflow_dataset_id)
            if not model:
                raise ApplicationError("KNOWLEDGE_REPLAY_TARGET_CONFLICT", "无法确定原有 RAGFlow 向量模型", 409)
            current = [
                doc for doc in manifest.documents if doc.is_current and doc.status not in {"deleting", "delete_failed"}
            ]
            routes: dict[UUID, str] = {}
            datasets: dict[bool, str | None] = {}
            waiting: list[UUID] = []
            for restricted in (False, True):
                documents = [doc for doc in current if doc.restricted == restricted]
                if not documents:
                    datasets[restricted] = None
                    continue
                kind = "restricted" if restricted else "shared"
                name = f"ea-replay-{kb_id.hex}-{manifest.sequence}-{kind}"
                dataset_id = await self._dataset(kb, name, model, build=not activate)
                if dataset_id in datasets.values():
                    raise ApplicationError("KNOWLEDGE_REPLAY_TARGET_CONFLICT", "共享与受限回放目标必须独立", 409)
                datasets[restricted] = dataset_id
                for doc in await self._sync(dataset_id, kb, documents, build=not activate):
                    if doc[1] is None:
                        waiting.append(doc[0])
                    else:
                        routes[doc[0]] = doc[1]
            if waiting:
                return {
                    "sequence": manifest.sequence, "ready": False, "pending_documents": [str(doc) for doc in waiting],
                }
            target = ReplayTarget(
                sequence=manifest.sequence,
                shared_dataset_id=datasets[False],
                restricted_dataset_id=datasets[True],
                documents=routes,
            )
            await self._save(kb_id, target, activate=activate)
            return {**target.model_dump(mode="json"), "ready": True, "active": activate}

    async def _dataset(self, kb: KnowledgeBase, name: str, model: str, *, build: bool) -> str:
        """创建或复用同一水位的数据集，保留原有旧数据集。"""
        found = await self.legacy.private_dataset_by_name(name)
        if not found and build:
            await self.legacy.create_dataset(
                name, kb.parser_id, kb.parse_type, model,
                self.native.settings.ragflow_language, permission="me",
            )
            found = await self.legacy.private_dataset_by_name(name)
        if found is None or found.dataset_id in (kb.ragflow_dataset_id, kb.restricted_dataset_id):
            raise ApplicationError("KNOWLEDGE_REPLAY_TARGET_CONFLICT", "无法核验独立的回放数据集", 409)
        if found.embedding_model != model:
            raise ApplicationError("KNOWLEDGE_REPLAY_TARGET_CONFLICT", "回放数据集向量模型与旧库不符", 409)
        return found.dataset_id

    async def _sync(
        self, dataset_id: str, kb: KnowledgeBase, documents: list[ReplayDocument], *, build: bool,
    ) -> list[tuple[UUID, str | None]]:
        """幂等上传并校验目标的文件、解析状态和检索来源。"""
        expected = {source.target_name for source in documents}
        listed = await self.legacy.list_documents(dataset_id)
        by_name = {item.name: item for item in listed}
        if len(by_name) != len(listed) or not by_name.keys() <= expected:
            raise ApplicationError("KNOWLEDGE_REPLAY_TARGET_CONFLICT", "回放数据集中有重名或清单外文档", 409)
        records: list[tuple[UUID, str | None]] = []
        probe: DocumentInfo | None = None
        for source in documents:
            item = by_name.get(source.target_name)
            if item is None:
                if not build:
                    raise ApplicationError("KNOWLEDGE_REPLAY_STALE", "目标缺少已核验文档", 409)
                if source.object_key is None:
                    raise ApplicationError("KNOWLEDGE_REPLAY_STALE", "当前版本缺少原件", 409)
                content = await self.native.objects.read(
                    source.object_key, max_bytes=self.native.settings.knowledge_max_file_bytes,
                )
                if len(content) != source.size or hashlib.sha256(content).hexdigest() != source.sha256:
                    raise ApplicationError("KNOWLEDGE_REPLAY_STALE", "回放原件字节与清单不符", 409)
                item = await self.legacy.upload_document(dataset_id, source.target_name, content, source.mime)
            await self._check_bytes(dataset_id, item.document_id, source)
            status = normalize_document_status(item.status)
            if status == "COMPLETED" and item.chunk_count:
                records.append((source.id, item.document_id))
                probe = probe or item
                continue
            if not build:
                raise ApplicationError("KNOWLEDGE_REPLAY_STALE", "目标文档尚未生成可检索片段", 409)
            if status in {"UNSTART", "FAIL", "CANCEL"}:
                await self.legacy.patch_document_parser(
                    dataset_id, item.document_id, kb.parser_id, kb.parse_type, source.parse_config,
                )
                await self.legacy.parse_documents(dataset_id, [item.document_id])
            records.append((source.id, None))
        if probe is not None and all(remote_id is not None for _, remote_id in records):
            await self._probe_search(dataset_id, probe.document_id)
        return records

    async def _check_bytes(self, dataset_id: str, remote_id: str, source: ReplayDocument) -> None:
        """从目标重新下载，逐份核对字节长度和 SHA-256。"""
        digest = hashlib.sha256()
        size = 0
        file = await self.legacy.download_document(dataset_id, remote_id)
        try:
            async for block in file.stream():
                size += len(block)
                if size > source.size:
                    raise ApplicationError("KNOWLEDGE_REPLAY_TARGET_CONFLICT", "目标原件长度与清单不符", 409)
                digest.update(block)
        finally:
            await file.aclose()
        if size != source.size or digest.hexdigest() != source.sha256:
            raise ApplicationError("KNOWLEDGE_REPLAY_TARGET_CONFLICT", "目标原件校验与清单不符", 409)

    async def _probe_search(self, dataset_id: str, remote_id: str) -> None:
        """对每个完整的数据集核对一次文档范围检索。"""
        page = await self.legacy.list_chunks(dataset_id, remote_id, 1, 10)
        probe = next((item.content.strip() for item in page.chunks if item.available and item.content.strip()), "")
        if not probe or not any(
            hit.dataset_id == dataset_id and hit.document_id == remote_id
            for hit in await self.legacy.retrieve([dataset_id], probe[:500], 5, 0, document_ids=[remote_id])
        ):
            raise ApplicationError("KNOWLEDGE_REPLAY_TARGET_CONFLICT", "目标索引未返回预期来源", 409)

    async def _save(self, kb_id: UUID, target: ReplayTarget, *, activate: bool) -> None:
        """用行锁核对当前水位，源库变化时保留原生路由。"""
        async with self.native.factory.begin() as session:
            kb = await session.get(KnowledgeBase, kb_id, with_for_update=True)
            if kb is None or (kb.backend, kb.migration_phase, kb.migration_sequence) != (
                "native", "replay", target.sequence,
            ):
                raise ApplicationError("KNOWLEDGE_REPLAY_STALE", "库或权限在核验期间变化，须重新准备", 409)
            mapping = target.model_dump(mode="json")
            if activate and kb.replay_target != mapping:
                raise ApplicationError("KNOWLEDGE_REPLAY_STALE", "目标映射在核验后变化，须重新准备", 409)
            kb.replay_target = mapping
            if activate:
                kb.migration_phase = REPLAY_LEGACY_PHASE
                kb.updated_at = datetime.now(UTC)
