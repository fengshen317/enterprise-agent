"""按知识库生成旧原件清册并校验复制到序列私有桶。"""

import argparse
import asyncio
import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

from pydantic import SecretStr
from sqlalchemy import select

from app.core.config import Settings
from app.core.database import Database
from app.core.errors import ApplicationError
from app.models.knowledge import KnowledgeBase, KnowledgeDocument
from app.services.knowledge_migration import migration_changes
from app.services.knowledge_native import NativeKnowledge, has_retirement_blockers
from app.services.knowledge_objects import KnowledgeObjectError, S3KnowledgeObjectStore
from app.services.knowledge_parsing import KnowledgeParsingError
from app.services.knowledge_replay import KnowledgeReplay
from app.services.ragflow import RagflowClient, RagflowClientProtocol


@dataclass(frozen=True, slots=True)
class SourceDocument:
    """盘点时固定每份原件的定位和校验数据。"""

    document_id: str
    workspace_id: str
    kb_id: str
    size: int
    sha256: str
    mime: str
    dataset_id: str | None
    remote_id: str | None

    @property
    def object_key(self) -> str:
        """目标对象键与业务文档标识绑定，失败时可安全续跑。"""
        return f"ws/{self.workspace_id}/kb/{self.kb_id}/doc/{self.document_id}/original"


async def inventory(database: Database, kb_id: UUID) -> list[SourceDocument]:
    """读取旧库可迁移清单，受限文档始终使用受限数据集。"""
    async with database.session_factory() as session:
        base = await session.get(KnowledgeBase, kb_id)
        if base is None or base.backend != "ragflow" or base.status != "ready":
            raise ValueError("只允许盘点已就绪的旧引擎知识库")
        docs = await session.scalars(select(KnowledgeDocument).where(
            KnowledgeDocument.kb_id == base.id, KnowledgeDocument.workspace_id == base.workspace_id,
            KnowledgeDocument.status.not_in(("deleting", "delete_failed")),
        ).order_by(KnowledgeDocument.created_at, KnowledgeDocument.id))
        return [
            SourceDocument(
                str(doc.id), str(doc.workspace_id), str(base.id), doc.size, doc.sha256, doc.mime,
                base.restricted_dataset_id if doc.restricted else base.ragflow_dataset_id, doc.ragflow_document_id,
            )
            for doc in docs
        ]


async def copy_one(
    source: SourceDocument, legacy: RagflowClientProtocol, store: S3KnowledgeObjectStore, max_bytes: int,
) -> str:
    """读取公开的原件下载契约，验证源与目标字节，再标记可对账。"""
    if not source.dataset_id or not source.remote_id:
        return "missing_source_mapping"
    if source.size > max_bytes:
        return "too_large"
    content = bytearray()
    download = await legacy.download_document(source.dataset_id, source.remote_id)
    try:
        async for block in download.stream():
            content.extend(block)
            if len(content) > max_bytes:
                return "too_large"
    finally:
        await download.aclose()
    if len(content) != source.size or hashlib.sha256(content).hexdigest() != source.sha256:
        return "source_checksum_mismatch"
    await store.put(source.object_key, bytes(content), source.mime, source.sha256)
    copied = await store.read(source.object_key, max_bytes=max_bytes)
    if len(copied) != source.size or hashlib.sha256(copied).hexdigest() != source.sha256:
        return "target_checksum_mismatch"
    return "verified"


async def run(kb_id: UUID, report: Path, *, copy: bool, stage: bool = False) -> int:
    """写逐项报告并返回失败数，原有 API 路由独立切换。"""
    settings = Settings()
    database = Database(settings)
    try:
        native = NativeKnowledge.configured(database.session_factory, settings) if stage else None
        try:
            if native is not None:
                await native.begin_staging(kb_id)
            documents = await inventory(database, kb_id)
            return await export(settings, report, documents, copy=copy, native=native)
        finally:
            if native is not None:
                await native.aclose()
    finally:
        await database.close()


async def export(
    settings: Settings, report: Path, documents: list[SourceDocument], *, copy: bool, native: NativeKnowledge | None,
) -> int:
    """先核对原件，再按需生成影子索引。"""
    if not copy:
        with report.open("w", encoding="utf-8") as output:
            for doc in documents:
                output.write(json.dumps({**asdict(doc), "object_key": doc.object_key, "status": "planned"}) + "\n")
        return 0
    if not settings.ragflow_api_key.get_secret_value() and settings.ragflow_api_key_file:
        key = settings.ragflow_api_key_file.read_text(encoding="utf-8").strip()
        settings = settings.model_copy(update={"ragflow_api_key": SecretStr(key)})
    legacy = RagflowClient(settings)
    store = native.objects if native else S3KnowledgeObjectStore(
        settings.knowledge_s3_url, settings.knowledge_s3_bucket,
        settings.knowledge_s3_access_key.get_secret_value(), settings.knowledge_s3_secret_key.get_secret_value(),
        settings.knowledge_s3_region,
    )
    failures = 0
    try:
        with report.open("a", encoding="utf-8") as output:
            for doc in documents:
                try:
                    status = await copy_one(doc, legacy, store, settings.knowledge_max_file_bytes)
                    if native and status == "verified":
                        status = await native.stage(UUID(doc.document_id), doc.object_key, doc.sha256)
                except (ApplicationError, KnowledgeObjectError) as exc:
                    status = exc.code if isinstance(exc, ApplicationError) else type(exc).__name__
                except (KnowledgeParsingError, TimeoutError) as exc:
                    status = type(exc).__name__
                failures += status != ("indexed" if native else "verified")
                output.write(json.dumps({**asdict(doc), "object_key": doc.object_key, "status": status}) + "\n")
                output.flush()
    finally:
        await legacy.aclose()
        if native is None:
            await asyncio.to_thread(store.close)
    return failures


async def transition(kb_id: UUID, phase: str) -> None:
    """使用内网服务配置执行明确的单库状态切换。"""
    config = Settings()
    if not config.knowledge_native_enabled:
        raise ValueError("请先启用 API 的原生知识库模式")
    database = Database(config)
    try:
        native = NativeKnowledge.configured(database.session_factory, config)
        try:
            count = await native.set_migration_phase(kb_id, phase)
        finally:
            await native.aclose()
    finally:
        await database.close()
    print(json.dumps({"library": str(kb_id), "phase": phase, "documents": count}))


async def check_retirement() -> None:
    """从业务数据库确认每个知识库都已停止依赖旧引擎。"""
    database = Database(Settings())
    try:
        async with database.session_factory() as session:
            pending = await has_retirement_blockers(session)
    finally:
        await database.close()
    if pending:
        raise SystemExit("仍有知识库依赖旧引擎或正在核对切换")
    print("知识库记录均允许退役旧引擎")


def write_report(target: Path, data: dict[str, object]) -> None:
    """原子替换清单，命令中断时不会留下半份可执行报告。"""
    output = NamedTemporaryFile(dir=target.parent, mode="w", encoding="utf-8", delete=False)
    path = Path(output.name)
    try:
        with output:
            json.dump(data, output, ensure_ascii=False, indent=2)
            output.write("\n")
        path.replace(target)
    finally:
        path.unlink(missing_ok=True)


async def report_migration(kb_id: UUID, target: Path, *, prepare: bool, after: int) -> None:
    """读取当前迁移日志，或冻结内容并核验回放清单。"""
    settings = Settings()
    database = Database(settings)
    try:
        if prepare:
            if not settings.knowledge_legacy_enabled or not settings.knowledge_native_enabled:
                raise ValueError("准备回放需要启用旧引擎及原生知识库")
            native = NativeKnowledge.configured(database.session_factory, settings)
            try:
                data = await native.prepare_replay(kb_id)
            finally:
                await native.aclose()
        else:
            async with database.session_factory.begin() as session:
                kb = await session.get(KnowledgeBase, kb_id, with_for_update=True)
                if kb is None or kb.migration_phase is None:
                    raise ValueError("知识库尚未开始迁移")
                if after > kb.migration_sequence:
                    raise ValueError("指定水位超过该库最新记录")
                data = {
                    "library_id": str(kb_id), "sequence": kb.migration_sequence,
                    "verified_sequence": kb.migration_verified_sequence,
                    "release_sequence": kb.migration_release_sequence,
                    "changes": await migration_changes(session, kb_id, after),
                }
        await asyncio.to_thread(write_report, target, data)
    finally:
        await database.close()


async def replay_target(kb_id: UUID, report: Path, expected_sequence: int | None) -> None:
    """把同一水位回放到隔离目标，并在显式激活时复核路由。"""
    settings = Settings()
    if not settings.knowledge_legacy_enabled or not settings.knowledge_native_enabled:
        raise ValueError("回放需要启用旧引擎及原生知识库")
    if not settings.ragflow_api_key.get_secret_value() and settings.ragflow_api_key_file:
        key = settings.ragflow_api_key_file.read_text(encoding="utf-8").strip()
        settings = settings.model_copy(update={"ragflow_api_key": SecretStr(key)})
    database = Database(settings)
    try:
        native = NativeKnowledge.configured(database.session_factory, settings)
        legacy = RagflowClient(settings)
        try:
            data = await KnowledgeReplay(native, legacy).run(kb_id, expected_sequence=expected_sequence)
        finally:
            await legacy.aclose()
            await native.aclose()
        await asyncio.to_thread(write_report, report, data)
    finally:
        await database.close()


def main() -> None:
    """默认盘点，显式指定复制时才向目标桶写入原件。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb", type=UUID)
    parser.add_argument("--report", type=Path)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--copy", action="store_true")
    actions.add_argument("--stage", action="store_true")
    actions.add_argument("--phase", choices=("trial", "rollback", "release", "resume"))
    actions.add_argument("--prepare-replay", action="store_true")
    actions.add_argument("--stage-replay", action="store_true")
    actions.add_argument("--activate-replay", action="store_true")
    actions.add_argument("--changes", action="store_true")
    actions.add_argument("--check-retirement", action="store_true")
    parser.add_argument("--after", type=int)
    parser.add_argument("--expected-sequence", type=int)
    args = parser.parse_args()
    if args.after is not None and (not args.changes or args.after < 0):
        parser.error("--after 仅用于 --changes，必须是非负整数")
    if args.activate_replay:
        if args.expected_sequence is None or args.expected_sequence < 0:
            parser.error("--activate-replay 需要暂存报告中的非负 --expected-sequence")
    elif args.expected_sequence is not None:
        parser.error("--expected-sequence 仅用于 --activate-replay")
    if args.check_retirement:
        if args.kb or args.report:
            parser.error("退役检查面向整个部署，无需设置 --kb 或 --report")
        asyncio.run(check_retirement())
        return
    if not args.kb:
        parser.error("单库迁移需要设置 --kb")
    if args.phase:
        try:
            asyncio.run(transition(args.kb, args.phase))
        except (ApplicationError, ValueError) as exc:
            raise SystemExit(str(exc)) from exc
        return
    if args.report is None:
        parser.error("盘点、复制、暂存和迁移清单需要设置 --report")
    try:
        if args.stage_replay or args.activate_replay:
            asyncio.run(replay_target(args.kb, args.report, args.expected_sequence))
            return
        if args.prepare_replay or args.changes:
            asyncio.run(report_migration(args.kb, args.report, prepare=args.prepare_replay, after=args.after or 0))
            return
        failures = asyncio.run(run(args.kb, args.report, copy=args.copy or args.stage, stage=args.stage))
    except (ApplicationError, KnowledgeObjectError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    if failures:
        raise SystemExit(f"{failures} 份原件尚未通过迁移校验")


if __name__ == "__main__":
    main()
