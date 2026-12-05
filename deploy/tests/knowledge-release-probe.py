"""在隔离发布项目中验证原生知识库镜像和外部依赖。"""

import asyncio
import hashlib
import sys
import tempfile
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

from app.core.config import Settings
from app.core.database import Database
from app.core.errors import ApplicationError
from app.services.knowledge_native import NativeKnowledge
from sqlalchemy import text


async def verify_office(spool: Path, source: bytes) -> None:
    """从处理进程发出作业，由无网络的容器产生 PDF。"""
    with tempfile.TemporaryDirectory(dir=spool, prefix="release-probe-") as temporary:
        # 转换器仅接受作业卷根目录中以 UUID 命名的任务。
        job = spool / str(uuid4())
        job.mkdir()
        try:
            (job / "source.docx").write_bytes(source)
            (job / "ready").touch()
            output = job / "preview.pdf"
            for _ in range(40):
                if output.exists() or (job / "failed").exists():
                    break
                await asyncio.sleep(0.5)
            assert output.read_bytes().startswith(b"%PDF-")
        finally:
            job.rename(Path(temporary) / "job")


async def main() -> None:
    """验证实际服务账号可访问测试数据，且目标容器能够转换文档。"""
    with ZipFile(BytesIO(sys.stdin.buffer.read()), metadata_encoding="gbk") as samples:
        office_source = samples.read("工单分流.docx")
    settings = Settings()
    database = Database(settings)
    worker = NativeKnowledge.configured(database.session_factory, settings)
    assert settings.knowledge_preview_spool is not None
    identity = uuid4()
    index_run = uuid4()
    collection = worker.vectors.collection("release-rehearsal", "1")
    key = f"ws/{identity}/release-probe.txt"
    content = "发布演练".encode()
    digest = hashlib.sha256(content).hexdigest()
    try:
        # 首次启动还要下载固定修订的权重，等待真实请求通过。
        async with asyncio.timeout(180):
            while True:
                try:
                    (vector,) = await worker.vectors.embed(settings.knowledge_embedding_model, [content.decode()])
                    break
                except ApplicationError as exc:
                    if exc.code != "KNOWLEDGE_EMBEDDING_UNAVAILABLE":
                        raise
                    await asyncio.sleep(5)
        async with database.session_factory() as session:
            assert (await session.execute(text("SELECT 1 FROM alembic_version"))).scalar_one() == 1
        await worker.objects.put(key, content, "text/plain", digest)
        assert (await worker.objects.head(key)).sha256 == digest
        assert await worker.objects.read(key, max_bytes=1024) == content
        await worker.vectors.ensure_collection(collection)
        await worker.vectors.upsert(collection, [{
            "id": str(identity),
            "vector": vector,
            "payload": {"workspace_id": str(identity), "run_id": str(index_run)},
        }])
        assert await worker.vectors.count_run(collection, index_run) == 1
        hits = await worker.vectors.query(collection, vector, identity, [index_run], 1)
        assert len(hits) == 1 and hits[0].chunk_id == identity
        await verify_office(settings.knowledge_preview_spool, office_source)
    finally:
        try:
            await worker.objects.delete(key)
        finally:
            await worker.aclose()
            await database.close()


if __name__ == "__main__":
    asyncio.run(main())
