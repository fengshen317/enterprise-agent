"""经共享作业卷调用隔离的 Office 转换进程并发布版本预览件。"""

import asyncio
import hashlib
import logging
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from uuid import UUID, uuid4

from pypdf import PdfReader, apply_configuration
from pypdf.errors import PdfReadError
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.knowledge_preview_converter import LEGACY_TARGETS, MAX_PREVIEW_BYTES, OFFICE_SUFFIXES
from app.models.knowledge import KnowledgeBase, KnowledgeDocument
from app.services.knowledge_objects import KnowledgeObjectError, S3KnowledgeObjectStore

LOG = logging.getLogger(__name__)
PREVIEW_LEASE_SECONDS = 150
PREVIEW_TIMEOUT_SECONDS = 100
PREVIEW_POLL_SECONDS = 2
MAX_PREVIEW_PAGE_COUNT = 5000


@dataclass(frozen=True, slots=True)
class PreviewJob:
    """仅在产生它的文档版本与当前租约下发布。"""

    id: UUID
    document_id: UUID
    object_key: str
    suffix: str
    digest: str


def _submit_job(job: Path, suffix: str, content: bytes, *, indexing: bool = False) -> None:
    """输入写完后再创建可领取标记。"""
    job.mkdir(mode=0o700, parents=True)
    (job / ("source" + suffix)).write_bytes(content)
    if indexing:
        (job / "index").touch()
    (job / "ready").touch(exist_ok=False)


def _read_job(job: Path, target: str = "pdf") -> bytes | None:
    """检查隔离进程的结果，拒绝越界输出和链接。"""
    if job.is_symlink():
        raise ValueError("预览目录无效")
    result = job / f"preview.{target}"
    if result.is_symlink():
        raise ValueError("预览件格式无效")
    if not result.is_file():
        if (job / "failed").exists():
            raise ValueError("Office 渲染失败")
        return None
    with result.open("rb") as stream:
        payload = stream.read(MAX_PREVIEW_BYTES + 1)
    signature = b"%PDF-" if target == "pdf" else b"PK\x03\x04"
    if not payload.startswith(signature) or len(payload) > MAX_PREVIEW_BYTES:
        raise ValueError("预览件格式或大小不符合要求")
    return payload


async def convert_legacy_office(spool: Path | None, filename: str, content: bytes) -> tuple[str, bytes]:
    """仅为索引转换旧格式，原件、版本和 PDF 预览均保持独立。"""
    suffix = Path(filename).suffix.lower()
    target = LEGACY_TARGETS.get(suffix)
    if target is None:
        return filename, content
    if spool is None:
        raise ValueError("未配置旧版 Office 转换服务，请检查知识库工作进程的共享目录")
    job = spool / str(uuid4())
    try:
        async with asyncio.timeout(PREVIEW_TIMEOUT_SECONDS):
            await asyncio.to_thread(_submit_job, job, suffix, content, indexing=True)
            while (result := await asyncio.to_thread(_read_job, job, target)) is None:  # noqa: ASYNC110
                await asyncio.sleep(0.25)
            return f"{filename[:-len(suffix)]}.{target}", result
    except TimeoutError as exc:
        raise ValueError("旧版 Office 转换超时，请检查转换服务后重试") from exc
    except (OSError, ValueError) as exc:
        raise ValueError(f"{suffix} 转换失败，请检查文件是否加密、损坏或转换结果过大") from exc
    finally:
        await asyncio.to_thread(shutil.rmtree, job, True)


def rendered_pdf_page_count(content: bytes) -> int | None:
    """只读取隔离转换器生成的 PDF 页树计数，损坏的预览不影响正文比对。"""
    if not content.startswith(b"%PDF-"):
        return None
    try:
        with apply_configuration(page_tree_maximum_entries=MAX_PREVIEW_PAGE_COUNT):
            reader = PdfReader(BytesIO(content), strict=True, xref_stream_maximum_entries=100_000)
            pages = reader.root_object["/Pages"]
            count = pages.get("/Count") if isinstance(pages, dict) else None
            return count if isinstance(count, int) and 0 < count <= MAX_PREVIEW_PAGE_COUNT else None
    except (PdfReadError, KeyError, RecursionError, ValueError):
        return None


class KnowledgePreviews:
    """独立处理预览，索引和原件下载在转换异常时照常运行。"""

    def __init__(
        self, factory: async_sessionmaker[AsyncSession], objects: S3KnowledgeObjectStore, spool: Path, max_bytes: int,
    ) -> None:
        """绑定处理进程使用的数据库、原件桶和隔离作业卷。"""
        self.factory, self.objects, self.spool, self.max_bytes = factory, objects, spool, max_bytes

    async def _claim(self) -> PreviewJob | None:
        """用行锁领取待处理版本，旧运行只写自己的临时目录。"""
        now = datetime.now(UTC)
        async with self.factory.begin() as session:
            doc = await session.scalar(
                select(KnowledgeDocument).join(KnowledgeBase, KnowledgeBase.id == KnowledgeDocument.kb_id).where(
                    KnowledgeBase.backend == "native", KnowledgeBase.status == "ready",
                    or_(KnowledgeBase.migration_phase.is_(None), KnowledgeBase.migration_phase != "trial"),
                    KnowledgeDocument.object_key.is_not(None),
                    KnowledgeDocument.status.in_(("uploaded", "parsing", "ready", "failed")),
                    or_(
                        KnowledgeDocument.error_code.is_(None),
                        KnowledgeDocument.error_code != "KNOWLEDGE_OBJECT_WRITE_FAILED",
                    ),
                    or_(*(func.lower(KnowledgeDocument.name).endswith(suffix) for suffix in sorted(OFFICE_SUFFIXES))),
                    or_(
                        KnowledgeDocument.preview_status.is_(None),
                        (KnowledgeDocument.preview_status == "pending") & (KnowledgeDocument.preview_lease_until < now),
                    ),
                ).order_by(KnowledgeDocument.created_at, KnowledgeDocument.id)
                .limit(1).with_for_update(of=KnowledgeDocument, skip_locked=True)
            )
            if doc is None or doc.object_key is None:
                return None
            if doc.preview_run_id is not None:
                await asyncio.to_thread(shutil.rmtree, self.spool / str(doc.preview_run_id), True)
            doc.preview_status, doc.preview_run_id = "pending", uuid4()
            doc.preview_lease_until = now + timedelta(seconds=PREVIEW_LEASE_SECONDS)
            return PreviewJob(doc.preview_run_id, doc.id, doc.object_key, Path(doc.name).suffix.lower(), doc.sha256)

    async def process_next(self) -> bool:
        """生成预览后用租约条件写回，异常仅标记该版本的预览状态。"""
        job = await self._claim()
        if job is None:
            return False
        path = self.spool / str(job.id)
        preview_key = None
        try:
            async with asyncio.timeout(PREVIEW_TIMEOUT_SECONDS):
                source = await self.objects.read(job.object_key, max_bytes=self.max_bytes)
                if hashlib.sha256(source).hexdigest() != job.digest:
                    raise ValueError("原件哈希不一致")
                await asyncio.to_thread(_submit_job, path, job.suffix, source)
                # 转换器运行在独立容器，完成信号通过共享卷发布。
                while (result := await asyncio.to_thread(_read_job, path)) is None:  # noqa: ASYNC110
                    await asyncio.sleep(0.25)
                object_key = f"{job.object_key}/previews/{job.id}.pdf"
                await self.objects.put(object_key, result, "application/pdf", hashlib.sha256(result).hexdigest())
                preview_key = object_key
        except (KnowledgeObjectError, OSError, ValueError, TimeoutError):
            LOG.warning("knowledge_preview_unavailable", extra={"document_id": str(job.document_id)})
        finally:
            await asyncio.to_thread(shutil.rmtree, path, True)
        async with self.factory.begin() as session:
            doc = await session.get(KnowledgeDocument, job.document_id, with_for_update=True)
            if doc is not None and doc.preview_run_id == job.id and doc.status != "deleting":
                doc.preview_key = preview_key
                doc.preview_status = "ready" if preview_key else "failed"
                doc.preview_run_id = None
                doc.preview_lease_until = None
        return True

    async def work_forever(self) -> None:
        """单独运行转换队列，短暂错误退避后继续。"""
        while True:
            try:
                if await self.process_next():
                    continue
            except Exception:
                LOG.exception("knowledge_preview_worker_failed")
            await asyncio.sleep(PREVIEW_POLL_SECONDS)
