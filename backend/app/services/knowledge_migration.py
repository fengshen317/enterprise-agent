"""知识库迁移日志与可回放的业务清单。"""

from datetime import UTC, datetime
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.knowledge import KnowledgeBase, KnowledgeDocument, KnowledgeMigrationChange

REPLAY_LEGACY_PHASE = "replay_legacy"
READ_ONLY_MIGRATION_PHASES = frozenset({"trial", "replay", REPLAY_LEGACY_PHASE})


class ReplayTarget(BaseModel):
    """回放水位、隔离数据集及生效版本的目标映射。"""

    sequence: int
    shared_dataset_id: str | None
    restricted_dataset_id: str | None
    documents: dict[UUID, str]


def record_change(
    session: AsyncSession, kb: KnowledgeBase, kind: str, payload: dict[str, object], document_id: UUID | None = None,
) -> None:
    """在持有库行锁的业务事务中分配连续序号并记录变更。"""
    if kb.migration_phase is None:
        return
    kb.migration_sequence += 1
    session.add(KnowledgeMigrationChange(
        kb_id=kb.id, sequence=kb.migration_sequence, kind=kind, document_id=document_id, payload=payload,
    ))


def document_snapshot(document: KnowledgeDocument) -> dict[str, object]:
    """固定版本、原件和旧引擎映射，供回放归并和校验。"""
    return {
        "id": str(document.id),
        "root_id": str(document.version_root_id or document.id),
        "version": document.version_number,
        "is_current": document.is_current,
        "published_at": document.published_at.isoformat() if document.published_at else None,
        "change_summary": document.change_summary,
        "restricted": document.restricted,
        "name": document.name,
        "mime": document.mime,
        "size": document.size,
        "sha256": document.sha256,
        "object_key": document.object_key,
        "ragflow_document_id": document.ragflow_document_id,
        "parse_config": document.parse_config,
        "status": document.status,
    }


async def migration_changes(session: AsyncSession, kb_id: UUID, after: int) -> list[dict[str, object]]:
    """按提交顺序读取指定水位之后的业务变更。"""
    rows = await session.scalars(select(KnowledgeMigrationChange).where(
        KnowledgeMigrationChange.kb_id == kb_id,
        KnowledgeMigrationChange.sequence > after,
    ).order_by(KnowledgeMigrationChange.sequence))
    return [{
        "sequence": item.sequence, "kind": item.kind,
        "document_id": str(item.document_id) if item.document_id else None,
        "payload": item.payload, "created_at": item.created_at.isoformat(),
    } for item in rows]


async def complete_native_upload(
    session: AsyncSession, document_id: UUID, saved: bool, *, cutoff: datetime | None = None,
) -> None:
    """幂等确认对象写入，后台恢复和请求重试共享同一事务记录。"""
    kb_id = await session.scalar(select(KnowledgeDocument.kb_id).where(KnowledgeDocument.id == document_id))
    if kb_id is None:
        return
    kb = await session.get(KnowledgeBase, kb_id, with_for_update=True)
    doc = await session.get(KnowledgeDocument, document_id, with_for_update=True)
    if kb is None or doc is None:
        return
    if cutoff is not None:
        if doc.status != "uploading" or doc.updated_at > cutoff:
            return
    elif doc.status != "uploading" and not (
        doc.status == "failed" and doc.error_code == "KNOWLEDGE_OBJECT_WRITE_FAILED"
    ):
        return
    doc.status = "uploaded" if saved else "failed"
    doc.error_code = None if saved else "KNOWLEDGE_OBJECT_WRITE_FAILED"
    doc.updated_at = datetime.now(UTC)
    if saved and kb.migration_phase is not None:
        record_change(session, kb, "document_saved", document_snapshot(doc), document_id)
