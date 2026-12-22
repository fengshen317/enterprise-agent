"""真实 PostgreSQL 下的知识库权限、文档状态与检索工具验收。"""

import asyncio
import json
import os
import re
import subprocess
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4
from zipfile import ZipFile

import httpx
import pytest
from boto3.session import Session
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import select

from app.agents.provider import ChatHistory, DeepSeekProvider
from app.channels.runtime import ChatGateway
from app.cli.knowledge_migrate import copy_one, inventory
from app.core.config import Settings
from app.core.errors import ApplicationError
from app.main import create_app
from app.models.document_control import DocumentControlReceipt
from app.models.identity import Workspace, WorkspaceMembership
from app.models.knowledge import KnowledgeBase, KnowledgeDocument
from app.schemas.chat import RunCreate
from app.schemas.knowledge import CHUNKER_COMPONENT, KNOWLEDGE_TOOL, KnowledgeSearchArgs
from app.services.chat_agent import ChatAgentExecutor
from app.services.knowledge import KnowledgeService
from app.services.knowledge_migration import migration_changes
from app.services.knowledge_native import NativeKnowledge
from app.services.knowledge_objects import KnowledgeObjectInfo, S3KnowledgeObjectStore
from app.services.knowledge_previews import KnowledgePreviews
from app.services.knowledge_replay import KnowledgeReplay
from app.services.knowledge_vectors import KnowledgeVectors
from app.services.ragflow import ChunkInfo, ChunkPage, DatasetInfo, DocumentFile, DocumentInfo, RetrievedChunk
from app.services.tools import ToolExecutor
from tests.auth_helpers import add_identity, cleanup_identities
from tests.test_agent_workbench_integration import agent_body
from tests.test_chat_agent_integration import response as model_response
from tests.test_chat_integration import settled

pytestmark = pytest.mark.integration
BACKEND_DIR = Path(__file__).resolve().parents[1]


class NoopProvider:
    """应用启动所需的最小模型替身。"""

    def validate(self) -> None:
        """测试不调用真实模型。"""

    async def stream(self, history: ChatHistory) -> AsyncIterator[str]:
        """返回固定正文。

        Args:
            history: 对话历史。

        Yields:
            固定文本。
        """
        yield "测试回答"

    async def summarize(self, previous: str, history: ChatHistory, max_characters: int) -> str:
        """返回固定摘要。

        Args:
            previous: 旧摘要。
            history: 新增历史。
            max_characters: 摘要预算。

        Returns:
            固定摘要。
        """
        return "摘要"


class FakeRagflow:
    """内存版 RAGFlow，验证应用编排而不发送真实网络请求。"""

    def __init__(self) -> None:
        """初始化空数据集。"""
        self.datasets: dict[str, dict[str, object]] = {}
        self.last_patch: dict[str, object] | None = None
        self.applied: list[str] = []
        self.parse_calls: list[tuple[str, list[str]]] = []
        self.last_retrieve: tuple[list[str], str, int, float] | None = None
        self.download_size_override: int | None = None
        self.retrieval_calls: list[tuple[list[str], list[str] | None]] = []
        self.ignore_document_filter = False

    @staticmethod
    def default_config() -> dict[str, object]:
        """返回与 1.0 实例结构一致的最小配置。

        Returns:
            parser_config。
        """
        return {
            CHUNKER_COMPONENT: {
                "chunk_token_size": 512,
                "delimiters": ["\n", "。", "；"],
                "overlapped_percent": 0.0,
                "parent_child": {"children_delimiter": "\n", "use_parent_child": False},
            },
            "Parser:HipSignsRhyme": {"pdf": {"parse_method": "DeepDOC"}},
        }

    async def create_dataset(
        self, name: str, parser_id: str, parse_type: int, embedding_model: str = "", language: str = "",
        *, permission: str | None = None,
    ) -> DatasetInfo:
        """创建内存 dataset。

        Args:
            name: 名称。
            parser_id: 解析器。
            parse_type: 解析类型。
            embedding_model: embedding 模型。
            language: 语言。
            permission: 模拟数据集权限。

        Returns:
            dataset 信息。
        """
        dataset_id = "ds-" + uuid4().hex
        config = self.default_config()
        self.datasets[dataset_id] = {
            "name": name, "parser_config": config, "docs": {}, "embedding_model": embedding_model or "original-model",
            "permission": permission or "me",
        }
        return DatasetInfo(dataset_id=dataset_id, parser_config=config)

    async def private_dataset_by_name(self, name: str) -> DatasetInfo | None:
        """按名称恢复待验收的数据集。"""
        for dataset_id, dataset in self.datasets.items():
            if dataset["name"] == name:
                assert dataset["permission"] == "me"
                return DatasetInfo(dataset_id=dataset_id, embedding_model=str(dataset["embedding_model"]))
        return None

    async def dataset_embedding_model(self, dataset_id: str) -> str:
        """模拟从已有数据集读取模型。"""
        return str(self.datasets[dataset_id]["embedding_model"])

    async def update_dataset(
        self,
        dataset_id: str,
        parser_id: str,
        parse_type: int,
        parser_config: dict[str, object],
        embedding_model: str = "",
    ) -> None:
        """保存 dataset 配置。

        Args:
            dataset_id: 数据集标识。
            parser_id: 解析器。
            parse_type: 解析类型。
            parser_config: 配置。
            embedding_model: embedding 模型。
        """
        self.datasets[dataset_id]["parser_config"] = parser_config

    async def upload_document(self, dataset_id: str, filename: str, content: bytes, content_type: str) -> DocumentInfo:
        """创建内存文档。

        Args:
            dataset_id: 数据集标识。
            filename: 文件名。
            content: 内容。
            content_type: MIME。

        Returns:
            文档信息。
        """
        document_id = "rd-" + uuid4().hex
        config = self.datasets[dataset_id]["parser_config"]
        docs = self.datasets[dataset_id]["docs"]
        assert isinstance(docs, dict)
        docs[document_id] = {
            "name": filename,
            "parser_config": config,
            "content": content,
            "mime": content_type,
        }
        return DocumentInfo(
            document_id=document_id,
            name=filename,
            status="UNSTART",
            parser_config=dict(config) if isinstance(config, dict) else {},
        )

    async def patch_document_parser(
        self,
        dataset_id: str,
        document_id: str,
        parser_id: str,
        parse_type: int,
        parser_config: dict[str, object],
    ) -> None:
        """保存文档解析配置。

        Args:
            dataset_id: 数据集标识。
            document_id: 文档标识。
            parser_id: 解析器。
            parse_type: 解析类型。
            parser_config: 配置。
        """
        docs = self.datasets[dataset_id]["docs"]
        assert isinstance(docs, dict)
        docs[document_id]["parser_config"] = parser_config
        self.last_patch = parser_config

    async def apply_dataset_parser_config(self, dataset_id: str) -> None:
        """记录知识库配置批量应用。

        Args:
            dataset_id: 数据集标识。
        """
        self.applied.append(dataset_id)

    async def parse_documents(self, dataset_id: str, document_ids: list[str]) -> None:
        """记录解析请求。

        Args:
            dataset_id: 数据集标识。
            document_ids: 文档列表。
        """
        self.parse_calls.append((dataset_id, list(document_ids)))

    async def list_documents(self, dataset_id: str) -> list[DocumentInfo]:
        """返回全部已完成文档。

        Args:
            dataset_id: 数据集标识。

        Returns:
            文档状态列表。
        """
        docs = self.datasets[dataset_id]["docs"]
        assert isinstance(docs, dict)
        replay = str(self.datasets[dataset_id]["name"]).startswith("ea-replay-")
        submitted = {item for key, ids in self.parse_calls if key == dataset_id for item in ids}
        return [
            DocumentInfo(
                document_id=document_id,
                name=str(item["name"]),
                status="COMPLETED" if not replay or document_id in submitted else "UNSTART",
                chunk_count=3 if not replay or document_id in submitted else 0,
                token_count=100,
                parser_config=item["parser_config"] if isinstance(item["parser_config"], dict) else {},
                progress=1.0,
            )
            for document_id, item in docs.items()
            if isinstance(item, dict)
        ]

    async def download_document(self, dataset_id: str, document_id: str) -> DocumentFile:
        """返回上传时保存的原文件。

        Args:
            dataset_id: 数据集标识。
            document_id: 文档标识。

        Returns:
            流式文件。
        """
        docs = self.datasets[dataset_id]["docs"]
        assert isinstance(docs, dict)
        item = docs.get(document_id)
        if not isinstance(item, dict):
            raise ApplicationError("RAGFLOW_REJECTED", "文档不存在", 502)
        content = item.get("content")
        raw = content if isinstance(content, bytes) else b""
        length = self.download_size_override if self.download_size_override is not None else len(raw)

        async def blocks() -> AsyncIterator[bytes]:
            """输出原文件字节。"""
            yield raw

        return DocumentFile(
            content_type=str(item.get("mime") or "text/plain"),
            content_length=length,
            blocks=blocks(),
        )

    async def list_chunks(self, dataset_id: str, document_id: str, page: int, size: int) -> ChunkPage:
        """返回固定 30 个分块的分页结果。

        Args:
            dataset_id: 数据集标识。
            document_id: 文档标识。
            page: 页码。
            size: 每页条数。

        Returns:
            分块分页结果。
        """
        total = 30
        start = (page - 1) * size
        chunks = [
            ChunkInfo(content=f"chunk {index}", available=index != 5)
            for index in range(start, min(start + size, total))
        ]
        return ChunkPage(total=total, chunks=chunks)

    async def delete_documents(self, dataset_id: str, document_ids: list[str]) -> None:
        """删除内存文档。

        Args:
            dataset_id: 数据集标识。
            document_ids: 文档列表。
        """
        docs = self.datasets[dataset_id]["docs"]
        assert isinstance(docs, dict)
        for document_id in document_ids:
            docs.pop(document_id, None)

    async def delete_dataset(self, dataset_id: str) -> None:
        """删除内存数据集。

        Args:
            dataset_id: 数据集标识。
        """
        self.datasets.pop(dataset_id, None)

    async def retrieve(
        self,
        dataset_ids: list[str],
        question: str,
        top_k: int,
        threshold: float,
        document_ids: list[str] | None = None,
    ) -> list[RetrievedChunk]:
        """返回带来源的内存片段。

        Args:
            dataset_ids: 允许的数据集。
            question: 查询。
            top_k: 返回条数。
            threshold: 阈值。
            document_ids: 文档过滤。

        Returns:
            检索片段。
        """
        self.last_retrieve = (list(dataset_ids), question, top_k, threshold)
        self.retrieval_calls.append((list(dataset_ids), document_ids))
        chunks: list[RetrievedChunk] = []
        for dataset_id in dataset_ids:
            dataset = self.datasets.get(dataset_id)
            if dataset is None:
                continue
            docs = dataset["docs"]
            assert isinstance(docs, dict)
            for document_id, item in docs.items():
                if document_ids and document_id not in document_ids and not self.ignore_document_filter:
                    continue
                if not isinstance(item, dict):
                    continue
                chunks.append(
                    RetrievedChunk(
                        content="知识库内容：" + question,
                        dataset_id=dataset_id,
                        document_id=document_id,
                        document_name=str(item["name"]),
                        similarity=0.9,
                        positions=[1],
                    )
                )
        return chunks[:top_k]

    async def aclose(self) -> None:
        """测试替身无需释放资源。"""


@pytest.fixture
async def knowledge_app() -> AsyncIterator[tuple[FastAPI, AsyncClient, FakeRagflow]]:
    """在专用测试库启动知识库应用。

    Yields:
        应用、管理员客户端与 RAGFlow 替身。
    """
    source = Settings()
    if not source.test_database_name:
        pytest.skip("未配置独立测试库")
    target = source.test_sqlalchemy_url
    assert target.database and target.database.endswith("_test")
    await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND_DIR,
        env={**os.environ, "EA_DATABASE_NAME": target.database},
        check=True,
    )
    settings = source.model_copy(
        update={
            "database_name": target.database,
            "environment": "test",
            "task_scheduler_enabled": False,
            "schedule_enabled": False,
            "knowledge_enabled": True,
            "ragflow_api_key": "test-key",
        }
    )
    fake = FakeRagflow()
    app = create_app(settings, NoopProvider(), ragflow_client=fake)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            scope = await add_identity(app, client, role="admin")
            app.state.test_scope = scope
            yield app, client, fake
    await cleanup_identities(app)


async def verify_review_takeover(native: NativeKnowledge, document_id: UUID) -> None:
    """在真实数据库模拟进程中断，接手者继承进度，旧工作进程不能再写或切换索引。"""
    work = await native._claim()
    assert work and work.document_id == document_id
    initial = await native._review_session(work)
    assert initial.cache == {} and initial.on_batch
    await asyncio.to_thread(initial.on_batch, 1, 3, {"partial": {"result": {"text": "已转录"}}})
    async with native.factory.begin() as session:
        doc = await session.get(KnowledgeDocument, document_id, with_for_update=True)
        assert doc and doc.active_run_id is None and 0.1 < doc.progress < 0.3
        doc.index_lease_until = datetime.now(UTC) - timedelta(seconds=1)
    replacement = await native._claim()
    assert replacement and replacement.document_id == document_id and replacement.id != work.id
    resumed = await native._review_session(replacement)
    assert resumed.cache == {"partial": {"result": {"text": "已转录"}}} and resumed.on_batch
    await asyncio.to_thread(resumed.on_batch, 3, 3, resumed.cache)
    with pytest.raises(ApplicationError) as lost:
        await asyncio.to_thread(initial.on_batch, 2, 3, {})
    assert lost.value.code == "REVIEW_LEASE_LOST"
    assert not await native._record_progress(work, 0.30)
    assert await native._build(replacement)


async def test_native_document_lifecycle(knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow]) -> None:
    """验证 PostgreSQL、MinIO、Qdrant 和正常 HTTP 入口的版本切换。"""
    s3_url = os.getenv("KNOWLEDGE_TEST_S3_URL")
    qdrant_url = os.getenv("KNOWLEDGE_TEST_QDRANT_URL")
    if not s3_url or not qdrant_url:
        pytest.skip("需要独立的 MinIO 和 Qdrant")
    app, client, legacy = knowledge_app
    service: KnowledgeService = app.state.knowledge_service
    bucket = f"sequence-kb-test-{uuid4().hex}"
    access_key = os.environ["KNOWLEDGE_TEST_S3_ACCESS_KEY"]
    secret_key = os.environ["KNOWLEDGE_TEST_S3_SECRET_KEY"]
    admin = Session(aws_access_key_id=access_key, aws_secret_access_key=secret_key).client(
        "s3", endpoint_url=s3_url, region_name="us-east-1",
    )
    await asyncio.to_thread(admin.create_bucket, Bucket=bucket)
    objects = S3KnowledgeObjectStore(s3_url, bucket, access_key, secret_key)
    real_embedding = os.getenv("KNOWLEDGE_TEST_EMBEDDING_URL")
    settings = service.settings.model_copy(update={
        "knowledge_native_enabled": True, "knowledge_qdrant_url": qdrant_url,
        "knowledge_embedding_url": real_embedding or "http://embedding.test/v1",
        "knowledge_embedding_model": os.getenv("KNOWLEDGE_TEST_EMBEDDING_MODEL", "fixture"),
        "knowledge_embedding_revision": uuid4().hex,
        "knowledge_embedding_dimensions": int(os.getenv("KNOWLEDGE_TEST_EMBEDDING_DIMENSIONS", "4")),
        "knowledge_tesseract_command": os.getenv("KNOWLEDGE_TEST_TESSERACT", ""),
        "knowledge_pdftoppm_command": os.getenv("KNOWLEDGE_TEST_PDFTOPPM", ""),
    })
    qdrant = httpx.AsyncHTTPTransport()

    async def send(request: httpx.Request) -> httpx.Response:
        """验证真实 Qdrant 协议，固定嵌入向量以使生命周期断言确定。"""
        if request.url.host == "embedding.test":
            payload = json.loads(request.content)
            return httpx.Response(200, json={"data": [
                {"index": i, "embedding": [1, 0, 0, 0]} for i, _ in enumerate(payload["input"])
            ]})
        return await qdrant.handle_async_request(request)

    vectors = KnowledgeVectors(settings, httpx.MockTransport(send))
    native = NativeKnowledge(service.factory, settings, objects, vectors)
    old_kb = await create_kb(client, "待迁移制度库")
    old_kb_id = UUID(str(old_kb["id"]))
    await upload_document(client, str(old_kb_id), "待迁移.txt")
    source = (await inventory(app.state.database, old_kb_id))[0]
    service.native, service.settings = native, settings
    try:
        assert await copy_one(source, legacy, objects, settings.knowledge_max_file_bytes) == "verified"
        assert await copy_one(source, legacy, objects, settings.knowledge_max_file_bytes) == "verified"
        await verify_library_migration(client, native, source.document_id, old_kb_id, source.object_key, source.sha256)
        await verify_replay_preparation(
            client, native, legacy, old_kb_id, source.document_id, app.state.test_scope.user_id,
        )
        kb = await create_kb(client)
        assert kb["engine"] == "native"
        docs_url = f"/api/knowledge-bases/{kb['id']}/documents"
        created = await client.post(
            docs_url, files={"file": ("guide.txt", b"LOT-7316 first version", "text/plain")},
            headers={"Idempotency-Key": "fixture-upload-1"},
        )
        assert created.status_code == 201, created.text
        first = created.json()
        assert first["original_available"] and not first["searchable"]
        first_url = f"/api/knowledge-documents/{first['id']}"
        duplicate = await client.post(
            docs_url, files={"file": ("guide.txt", b"LOT-7316 first version", "text/plain")},
            headers={"Idempotency-Key": "fixture-upload-1"},
        )
        assert duplicate.json()["id"] == first["id"]
        ranged = await client.get(f"{first_url}/file", headers={"Range": "bytes=0-7"})
        assert ranged.status_code == 206 and ranged.content == b"LOT-7316"
        assert (await client.get(f"{first_url}/file", headers={"Range": "bytes=999-"})).status_code == 416
        await verify_review_takeover(native, UUID(first["id"]))
        draft = await client.post(
            f"{first_url}/versions", data={"change_summary": "更换说明"},
            files={"file": ("guide.txt", b"LOT-7316 second version", "text/plain")},
        )
        assert draft.status_code == 201, draft.text
        second = draft.json()
        assert second["version_number"] == 2 and second["is_current"] is False
        history = await client.get(f"{first_url}/versions")
        assert history.status_code == 200, history.text
        author = (await client.get("/api/auth/me")).json()["user"]["display_name"]
        assert [(row["id"], row["uploaded_by_name"]) for row in history.json()] == [
            (second["id"], author), (first["id"], author),
        ]
        assert await native.process_next()
        query_url = f"/api/knowledge-bases/{kb['id']}/retrieval-test"
        before = await client.post(query_url, json={"query": "LOT-7316"})
        assert before.json()["chunks"][0]["document_id"] == first["id"], before.text
        second_url = f"/api/knowledge-documents/{second['id']}"
        diff = await client.get(f"{second_url}/version-diff", params={"against": first["id"]})
        assert "+LOT-7316 second version" in diff.json()["lines"], diff.text
        published = await client.post(f"{second_url}/activate-version", json={"expected_current_id": first["id"]})
        assert published.status_code == 200, published.text
        after = await client.post(query_url, json={"query": "LOT-7316"})
        assert after.json()["chunks"][0]["document_id"] == second["id"], after.text
        old = await client.get(f"{first_url}/file")
        assert old.content == b"LOT-7316 first version"
        listed = await client.get(docs_url)
        assert [doc["id"] for doc in listed.json()] == [second["id"]]
        owner = app.state.test_scope
        slug = await workspace_slug(app, owner.user_id)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as reader:
            viewer = await add_identity(app, reader, workspace=slug)
            restricted = await client.post(
                docs_url, files={"file": ("restricted.txt", b"SECRET-09172 restricted evidence", "text/plain")},
                data={"readers": json.dumps({"user_ids": [str(owner.user_id), str(viewer.user_id)]})},
            )
            assert restricted.status_code == 201, restricted.text
            restricted_id = restricted.json()["id"]
            restricted_url = f"/api/knowledge-documents/{restricted_id}"
            assert await native.process_next()
            visible = await reader.post(query_url, json={"query": "SECRET-09172"})
            assert visible.json()["chunks"][0]["document_id"] == restricted_id
            revoke = await client.post(f"{restricted_url}/readers", json={"user_ids": [str(owner.user_id)]})
            assert revoke.status_code == 200, revoke.text
            denied = await reader.get(f"{restricted_url}/file", headers={"Range": "bytes=0-8"})
            assert denied.status_code == 404
            assert (await reader.get(f"{restricted_url}/versions")).status_code == 404
            hidden = await reader.post(query_url, json={"query": "SECRET-09172"})
            assert restricted_id not in {chunk["document_id"] for chunk in hidden.json()["chunks"]}
            if spool := os.getenv("KNOWLEDGE_TEST_PREVIEW_SPOOL"):
                await verify_office_preview(client, reader, native, str(kb["id"]), owner.user_id, Path(spool))
        await verify_controlled_lifecycle(app, client, native, slug)
        await verify_structure_preview(client, native)
        if real_embedding:
            await evaluate_native_baseline(client, native)
    finally:
        await qdrant.aclose()
        await native.aclose()
        admin.close()


async def verify_structure_preview(client: AsyncClient, native: NativeKnowledge) -> None:
    """同一 Word 样本的试解析、建库与父块检索必须一致。"""
    from tests.test_knowledge_parsing import _package

    kb = await create_kb(client, "结构化检索")
    url = f"/api/knowledge-bases/{kb['id']}"
    policy = {"max_chunk_characters": 256, "long_span_overlap_characters": 16, "parent_characters": 1300,
              "chunk_options": {"engine": "native", "boundary": "figure", "image_ocr": False}}
    assert (await client.patch(f"{url}/native-parse-settings", json=policy)).status_code == 200
    saved_options = (await client.get(url)).json()["native_parse_settings"]["chunk_options"]
    assert saved_options["engine"] == "native" and saved_options["image_ocr"] is False
    assert saved_options["boundary"] == "figure"
    pasted = await client.post(f"{url}/document-preview", data={"policy": json.dumps(policy), "include_source": "true"},
                               files={"file": ("段落.txt", "首段。\n\n末段。".encode("gb18030"))})
    assert pasted.status_code == 200 and "末段" in pasted.json()[0]["content"]
    assert pasted.json()[0]["positions"][0]["text_source"] == "首段。\n\n末段。"
    xml = '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
    for text in ("第一章 登记", "填报岗位" * 72, "质检编号", "第二章 保存", "归档资料"):
        xml += f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"
    data = _package({"word/document.xml": xml + "</w:body></w:document>"})
    file = {"file": ("审核记录.docx", data)}
    preview = await client.post(f"{url}/document-preview", data={"policy": json.dumps(policy)}, files=file)
    assert preview.status_code == 200, preview.text
    assert len(preview.json()) >= 3
    uploaded = await client.post(f"{url}/documents", files=file)
    assert uploaded.status_code == 201, uploaded.text
    assert await native.process_next()
    saved = await client.get(f"/api/knowledge-documents/{uploaded.json()['id']}/chunks")
    assert saved.json()["chunks"] == preview.json(), saved.text
    first = saved.json()["chunks"][0]["positions"][0]
    assert first["fulltext_version"] == 1
    assert any(c["positions"][0].get("fulltext_continue") for c in saved.json()["chunks"])
    assert saved.json()["strategy"]["id"] == "native-parent-child-v1"
    assert "1300" in saved.json()["strategy"]["description"]
    result = await client.post(f"{url}/retrieval-test", json={"query": "质检编号", "threshold": 1})
    assert "填报岗位" in result.json()["chunks"][0]["content"], result.text
    summary = await client.post(f"{url}/retrieval-test", json={"query": "总结审核记录", "threshold": 1})
    assert "归档资料" in summary.json()["chunks"][0]["content"], summary.text

    # 独立验收新策略的持久化 IR，旧库的分块与检索行为继续由上面的用例覆盖。
    from sqlalchemy import select

    from app.models.knowledge import KnowledgeIndexRun
    from app.services.knowledge_general import assets
    from app.services.knowledge_ir import DocumentIR
    from app.services.knowledge_parsing import render_document

    if (assets() / "cl100k_base.tiktoken").is_file():
        policy["chunk_options"] = {"engine": "native", "boundary": "section", "token_target": 64}
        assert (await client.patch(f"{url}/native-parse-settings", json=policy)).status_code == 200
        raw = {"file": ("中间结构.txt", "原始收料记录。\n\n归档事项。".encode())}
        trial = await client.post(f"{url}/document-preview", data={"policy": json.dumps(policy)}, files=raw)
        upload = await client.post(f"{url}/documents", files=raw)
        assert trial.status_code == 200 and upload.status_code == 201
        assert await native.process_next()
        indexed = await client.get(f"/api/knowledge-documents/{upload.json()['id']}/chunks")
        assert indexed.json()["chunks"] == trial.json()
        async with native.factory() as session:
            payload = await session.scalar(select(KnowledgeIndexRun.document_ir).where(
                KnowledgeIndexRun.id == UUID(indexed.json()["index_run_id"])))
        assert payload is not None
        ir = DocumentIR.model_validate(payload)
        assert len(ir.blocks) == 2
        assert [c.text for c in render_document(ir)] == [c["content"] for c in indexed.json()["chunks"]]
        policy["chunk_options"] = {"engine": "native", "boundary": "figure", "image_ocr": False}
        assert (await client.patch(f"{url}/native-parse-settings", json=policy)).status_code == 200

    # 数据集不随代码分发，本地验收时传入 InduOCRBench 的彩色拼接样本。
    if sample := os.getenv("KNOWLEDGE_TEST_STRUCTURE_PDF"):
        policy.pop("chunk_options")
        assert (await client.patch(f"{url}/native-parse-settings", json=policy)).status_code == 200
        pdf = Path(sample)
        files = {"file": (pdf.name, await asyncio.to_thread(pdf.read_bytes))}
        trial = await client.post(f"{url}/document-preview", data={"policy": json.dumps(policy)}, files=files)
        assert trial.status_code == 200, trial.text
        parents = {item["positions"][0]["parent_id"] for item in trial.json()}
        assert len(parents) == 3, trial.text
        stored = await client.post(f"{url}/documents", files=files)
        assert stored.status_code == 201, stored.text
        assert await native.process_next()
        indexed = await client.get(f"/api/knowledge-documents/{stored.json()['id']}/chunks")
        assert indexed.json()["chunks"] == trial.json(), indexed.text
        found = await client.post(f"{url}/retrieval-test", json={"query": "事件分析", "threshold": 1})
        assert "供应链" in found.json()["chunks"][0]["content"], found.text
        overview = await client.post(f"{url}/retrieval-test", json={
            "query": "2022 年 工 业 信 息 安 全都讲了什么", "threshold": 1,
        })
        hit = overview.json()["chunks"][0]
        assert hit["document_id"] == stored.json()["id"]
        assert all(term in hit["content"] for term in ("事件分析", "政策动向", "技术趋势", "产业发展", "供应链"))
        print(f"彩色 PDF 一致性通过，父块 {len(parents)}，子块 {len(trial.json())}")


async def verify_controlled_lifecycle(app: FastAPI, admin: AsyncClient, native: NativeKnowledge, slug: str) -> None:
    """覆盖受控初版发布、换版及拒绝旧路由绕过审批。"""
    base = await admin.post("/api/knowledge-bases", json={
        "name": "质量试点", "visibility": "workspace", "control_kind": "department", "control_owner": "质量部",
    })
    assert base.status_code == 201, base.text
    base_id = base.json()["id"]
    prefix = "/api/document-control"
    ask_url = f"{prefix}/libraries/{base_id}/ask"
    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="http://test") as reviewer,
        AsyncClient(transport=transport, base_url="http://test") as reader,
    ):
        approver = await add_identity(app, reviewer, workspace=slug)
        employee = await add_identity(app, reader, workspace=slug)
        recipients = {"recipient_ids": [str(employee.user_id)]}
        first = await upload_document(admin, base_id, "control.txt", b"QC-LEASE-018 retain 24 hours")
        first_file = f"/api/knowledge-documents/{first['id']}"
        first_flow = f"{prefix}/documents/{first['id']}"
        assert first["is_current"] is False
        assert (await reader.get(f"{first_file}/file")).status_code == 404
        assert (await reader.get(f"{first_file}/chunks")).status_code == 404
        ready_to_build = (await admin.get(f"{first_file}/chunks")).json()
        assert ready_to_build["chunks"] == [] and ready_to_build["index_run_id"] is None
        assert ready_to_build["strategy"]["format"] == "txt"
        assert await native.process_next()
        inspected = (await admin.get(f"{first_file}/chunks", params={"limit": 1})).json()
        assert inspected["version_number"] == 1 and inspected["index_run_id"]
        chunk = inspected["chunks"][0]
        assert chunk["content"] == "QC-LEASE-018 retain 24 hours" and chunk["char_count"] == len(chunk["content"])
        assert chunk["ordinal"] == 0 and chunk["positions"][0]["line_start"] == 1
        assert inspected["strategy"]["max_chunk_characters"] == 512
        assert inspected["strategy"]["long_span_overlap_characters"] == 64
        assert (await admin.get(f"{first_file}/chunks", params={"index_run_id": uuid4()})).status_code == 409
        assert (await admin.get(first_file)).json()["published_at"] is None
        assert (await reader.post(ask_url, json={"question": "QC-LEASE-018"})).json()["mode"] == "no_evidence"
        assert (await admin.post(
            f"{first_file}/activate-version", json={"expected_current_id": first["id"]},
        )).status_code == 409
        assert (await admin.post(f"{first_flow}/release", json=recipients)).status_code == 409
        assigned = await admin.post(f"{first_flow}/submit", json={"reviewer_id": str(approver.user_id)})
        assert assigned.status_code == 204, assigned.text
        assert (await reviewer.get(f"{first_file}/file")).content == b"QC-LEASE-018 retain 24 hours"
        assert (await reader.post(f"{first_flow}/decide", json={"decision": "approve"})).status_code == 404
        approved = await reviewer.post(f"{first_flow}/decide", json={"decision": "approve"})
        assert approved.status_code == 204, approved.text
        assert (await reader.get(f"{first_file}/file")).status_code == 404
        released = await admin.post(f"{first_flow}/release", json=recipients)
        assert released.status_code == 204, released.text
        # 浏览器在首次响应丢失后可能晚于索引完成才重试，不能重复重建现行版。
        operation = uuid4()
        headers = {"Idempotency-Key": str(operation)}
        queued = await admin.post(f"{first_file}/parse", json={}, headers=headers)
        assert queued.status_code == 200 and queued.json()["status"] == "uploaded"
        assert await native.process_next()
        rebuilt = (await admin.get(f"{first_file}/chunks")).json()["index_run_id"]
        assert rebuilt and rebuilt != inspected["index_run_id"]
        receipt = (await admin.get(f"{first_file}/operations/{operation}")).json()
        assert receipt["write_request_id"] == queued.headers["X-Request-ID"]
        assert receipt["document"]["status"] == "ready" and receipt["document"]["searchable"]
        replayed = await admin.post(f"{first_file}/parse", json={}, headers=headers)
        assert replayed.status_code == 200 and replayed.json()["status"] == "ready"
        assert (await admin.get(f"{first_file}/chunks")).json()["index_run_id"] == rebuilt
        result = (await reader.post(ask_url, json={"question": "QC-LEASE-018"})).json()
        assert result["sources"][0]["document_id"] == first["id"]

        uploaded = await admin.post(
            f"{first_file}/versions", data={"change_summary": "延长留样时间"},
            files={"file": ("control.txt", b"QC-LEASE-018 retain 48 hours", "text/plain")},
        )
        assert uploaded.status_code == 201, uploaded.text
        second_id = uploaded.json()["id"]
        second_file = f"/api/knowledge-documents/{second_id}"
        second_flow = f"{prefix}/documents/{second_id}"
        assert await native.process_next()
        assert (await admin.post(
            f"{second_flow}/submit", json={"reviewer_id": str(approver.user_id)},
        )).status_code == 204
        diff = await reviewer.get(f"{second_file}/version-diff", params={"against": first["id"]})
        assert diff.status_code == 200 and "+QC-LEASE-018 retain 48 hours" in diff.json()["lines"]
        assert (await reviewer.post(f"{second_flow}/decide", json={"decision": "approve"})).status_code == 204
        old = (await reader.post(ask_url, json={"question": "QC-LEASE-018"})).json()
        assert old["sources"][0]["document_id"] == first["id"]
        assert (await admin.post(f"{second_flow}/release", json=recipients)).status_code == 204
        assert (await reader.get(f"{first_file}/file", headers={"Range": "bytes=0-9"})).status_code == 404
        assert (await reader.get(f"{first_file}/chunks")).status_code == 404
        latest = (await reader.post(ask_url, json={"question": "QC-LEASE-018"})).json()
        assert [source["document_id"] for source in latest["sources"]] == [second_id]
        receipts = (await reader.get(f"{prefix}/inbox")).json()["receipts"]
        issue = next(item["issue_id"] for item in receipts if item["document_id"] == second_id)
        ack_url = f"{prefix}/issues/{issue}/acknowledge"
        assert (await reader.post(ack_url, json={})).status_code == 204
        assert (await reader.post(ack_url, json={})).status_code == 204
        receipts = (await reader.get(f"{prefix}/inbox")).json()["receipts"]
        assert not any(item["issue_id"] == issue for item in receipts)
        async with native.factory() as session:
            assert await session.scalar(select(DocumentControlReceipt.acknowledged_at).where(
                DocumentControlReceipt.issue_id == UUID(issue),
            ))
        if sample := os.getenv("KNOWLEDGE_TEST_STRUCTURE_PDF"):
            pdf = Path(sample)
            uploaded = await upload_document(admin, base_id, pdf.name, await asyncio.to_thread(pdf.read_bytes))
            assert await native.process_next()
            flow = f"{prefix}/documents/{uploaded['id']}"
            assert (await admin.post(f"{flow}/submit", json={"reviewer_id": str(approver.user_id)})).status_code == 204
            assert (await reviewer.post(f"{flow}/decide", json={"decision": "approve"})).status_code == 204
            assert (await admin.post(f"{flow}/release", json=recipients)).status_code == 204
            conversation = (await reader.post("/api/conversations", json={"title": "概览验收"})).json()["id"]
            run = await reader.post(f"/api/conversations/{conversation}/runs", json={
                "content": "2022 年 工 业 信 息 安 全都讲了什么", "idempotency_key": "overview-reader",
            })
            assert run.status_code == 202, run.text
            final = await settled(reader, run.json()["run"]["id"])
            assert final["run"]["status"] == "completed", final
            assert "供应链" in final["message"]["content"], final["message"]["content"]
            assert "[1]" in final["message"]["content"]


async def verify_office_preview(
    client: AsyncClient, reader: AsyncClient, native: NativeKnowledge, kb_id: str, owner_id: UUID, spool: Path,
) -> None:
    """使用实际隔离转换任务验证 PDF、原件及预览授权。"""
    sample = BACKEND_DIR.parent / "frontend/public/knowledge-evaluation-sample.zip"
    with ZipFile(sample, metadata_encoding="gbk") as archive:
        source = archive.read("工单分流.docx")
    response = await client.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        files={
            "file": (
                "工单分流.docx",
                source,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ),
        },
        data={"readers": json.dumps({"user_ids": [str(owner_id)]})},
    )
    assert response.status_code == 201, response.text
    doc_url = f"/api/knowledge-documents/{response.json()['id']}"
    previews = KnowledgePreviews(native.factory, native.objects, spool, native.settings.knowledge_max_file_bytes)
    assert await previews.process_next()
    meta = await client.get(doc_url)
    assert meta.json()["preview_status"] == "ready", meta.text
    assert not meta.json()["searchable"]
    file = await client.get(f"{doc_url}/file?preview=1", headers={"Range": "bytes=0-4"})
    assert file.status_code == 206 and file.content == b"%PDF-", file.text
    assert file.headers["content-type"] == "application/pdf"
    assert (await reader.get(f"{doc_url}/file?preview=1")).status_code == 404
    assert (await client.get(f"{doc_url}/file?download=1")).content == source
    assert await native.process_next()


async def verify_library_migration(
    client: AsyncClient, native: NativeKnowledge, doc_id: str, kb_id: UUID, key: str, digest: str,
) -> None:
    """旧映射与稳定引用跨过影子、只读试切、回滚和放开写入。"""
    base = f"/api/knowledge-bases/{kb_id}"
    file = f"/api/knowledge-documents/{doc_id}/file"
    test_url = f"{base}/retrieval-test"
    input_data = {"query": "EA-KB-TOKEN"}
    await native.begin_staging(kb_id)
    transient = await upload_document(client, str(kb_id), "暂存期间删除.txt")
    deleted = await client.post(f"/api/knowledge-documents/{transient['id']}/delete")
    assert deleted.status_code == 204, deleted.text
    async with native.factory() as session:
        changes = await migration_changes(session, kb_id, 0)
    assert [item["sequence"] for item in changes] == [1, 2, 3]
    assert [item["kind"] for item in changes] == ["document_registered", "document_saved", "document_deleted"]
    await client.get(f"{base}/documents")
    assert await native.stage(UUID(doc_id), key, digest) == "indexed"
    assert await native.stage(UUID(doc_id), key, digest) == "indexed"
    assert (await client.get(base)).json()["engine"] == "ragflow"
    legacy_result = await client.post(test_url, json=input_data)
    shadow = await client.post(f"{test_url}?shadow=true", json=input_data)
    assert shadow.status_code == 200, shadow.text
    assert shadow.json()["chunks"][0]["content"] == "EA-KB-TOKEN"
    assert legacy_result.json()["chunks"][0]["content"] != shadow.json()["chunks"][0]["content"]

    original_head = native.objects.head

    async def change_during_check(object_key: str) -> KnowledgeObjectInfo:
        """原件和片段均相同，管理员写入仍应令切换验收过期。"""
        info = await original_head(object_key)
        changed = await client.post(base, json={
            "name": "核验期间更新名称", "visibility": "workspace", "parser_settings": {"chunk_token_size": 128},
        })
        assert changed.status_code == 200, changed.text
        return info

    with (
        patch.object(native.objects, "head", side_effect=change_during_check),
        pytest.raises(ApplicationError) as error,
    ):
        await native.set_migration_phase(kb_id, "trial")
    assert error.value.code == "KNOWLEDGE_MIGRATION_INCOMPLETE"
    assert (await client.get(base)).json()["engine"] == "ragflow"
    assert await native.set_migration_phase(kb_id, "trial") == 1
    assert (await client.get(base)).json()["migration_phase"] == "trial"
    assert (await client.get(file, headers={"Range": "bytes=0-1"})).content == b"EA"
    assert (await client.get(f"/api/knowledge-documents/{doc_id}")).json()["chunk_count"] == 1
    blocked = await client.post(f"{base}/documents", files={"file": ("new.txt", b"new", "text/plain")})
    assert blocked.status_code == 409, blocked.text
    assert (await client.post(test_url, json=input_data)).json()["chunks"][0]["document_id"] == doc_id
    assert await native.set_migration_phase(kb_id, "rollback") == 1
    assert (await client.get(base)).json()["engine"] == "ragflow"
    assert (await client.get(f"/api/knowledge-documents/{doc_id}")).json()["chunk_count"] == 3
    assert (await client.get(file)).content == b"EA-KB-TOKEN"
    assert await native.set_migration_phase(kb_id, "trial") == 1
    assert await native.set_migration_phase(kb_id, "release") == 1
    assert (await client.get(base)).json()["migration_phase"] == "released"
    with pytest.raises(ApplicationError):
        await native.set_migration_phase(kb_id, "rollback")


async def verify_replay_preparation(
    client: AsyncClient, native: NativeKnowledge, legacy: FakeRagflow, kb_id: UUID, first_id: str, owner_id: UUID,
) -> None:
    """已放开写入的旧库可冻结并对账，撤权会推进新的核验水位。"""
    base = f"/api/knowledge-bases/{kb_id}"
    upload = await client.post(
        f"{base}/documents",
        files={"file": ("受限增量.txt", b"CHANGE-RESTRICTED", "text/plain")},
        data={"readers": json.dumps({"user_ids": [str(owner_id)]})},
        headers={"Idempotency-Key": "migration-replay-upload"},
    )
    assert upload.status_code == 201, upload.text
    restricted_id = upload.json()["id"]
    assert await native.process_next()
    draft = await client.post(
        f"/api/knowledge-documents/{first_id}/versions",
        files={"file": ("替换后.txt", b"CHANGE-VERSION", "text/plain")},
    )
    assert draft.status_code == 201, draft.text
    new_id = draft.json()["id"]
    assert await native.process_next()
    publish = await client.post(f"/api/knowledge-documents/{new_id}/activate-version", json={
        "expected_current_id": first_id,
    })
    assert publish.status_code == 200, publish.text
    manifest = await native.prepare_replay(kb_id)
    assert manifest["release_sequence"] == 4
    assert manifest["verified_sequence"] == 4
    docs = manifest["documents"]
    assert isinstance(docs, list)
    assert {row["id"] for row in docs if row["is_current"]} == {new_id, restricted_id}
    assert next(row for row in docs if row["id"] == restricted_id)["readers"] == [str(owner_id)]
    events = manifest["changes"]
    assert isinstance(events, list)
    assert [event["kind"] for event in events] == [
        "document_registered", "document_saved", "document_registered", "document_saved", "version_activated",
    ]
    blocked = await client.post(f"/api/knowledge-documents/{restricted_id}/delete")
    assert blocked.status_code == 409, blocked.text
    replay = KnowledgeReplay(native, legacy)
    original_upload = legacy.upload_document

    async def lose_receipt(dataset_id: str, filename: str, content: bytes, content_type: str) -> DocumentInfo:
        """模拟目标已保存原件，但进程没有收到上传回执。"""
        await original_upload(dataset_id, filename, content, content_type)
        raise ApplicationError("RAGFLOW_TIMEOUT", "隔离测试：上传回执超时", 504)

    with (
        patch.object(legacy, "upload_document", side_effect=lose_receipt),
        pytest.raises(ApplicationError, match="上传回执超时"),
    ):
        await replay.run(kb_id)
    pending = await replay.run(kb_id)
    assert not pending["ready"] and set(pending["pending_documents"]) == {new_id, restricted_id}
    target = await replay.run(kb_id)
    assert target["ready"] and not target["active"]
    assert await replay.run(kb_id) == target
    assert set(target["documents"]) == {new_id, restricted_id}
    change_readers = await client.post(f"/api/knowledge-documents/{restricted_id}/readers", json={"user_ids": []})
    assert change_readers.status_code == 200, change_readers.text
    updated = await native.prepare_replay(kb_id)
    assert updated["sequence"] == len(events) + 5
    with pytest.raises(ApplicationError) as stale:
        await replay.run(kb_id, expected_sequence=int(target["sequence"]))
    assert stale.value.code == "KNOWLEDGE_REPLAY_STALE"

    assert (await replay.run(kb_id))["ready"] is False
    ready = await replay.run(kb_id)
    sequence = int(ready["sequence"])
    shared = legacy.datasets[str(ready["shared_dataset_id"])]["docs"]
    assert isinstance(shared, dict) and len(shared) == 1
    record = next(iter(shared.values()))
    original = record["content"]
    record["content"] = b"corrupted"
    with pytest.raises(ApplicationError) as corrupted:
        await replay.run(kb_id, expected_sequence=sequence)
    assert corrupted.value.code == "KNOWLEDGE_REPLAY_TARGET_CONFLICT"
    assert (await client.get(base)).json()["migration_phase"] == "replay"
    record["content"] = original
    assert (await replay.run(kb_id, expected_sequence=sequence))["active"] is True
    assert (await replay.run(kb_id, expected_sequence=sequence))["active"] is True
    assert (await client.get(base)).json()["migration_phase"] == "replay_legacy"
    result = await client.post(f"{base}/retrieval-test", json={"query": "CHANGE-VERSION"})
    assert result.status_code == 200, result.text
    assert [chunk["document_id"] for chunk in result.json()["chunks"]] == [new_id]
    assert result.json()["chunks"][0]["document_name"] == "替换后.txt"
    assert (await client.get(f"/api/knowledge-documents/{first_id}/file")).content == b"EA-KB-TOKEN"
    assert (await client.post(f"/api/knowledge-documents/{new_id}/delete")).status_code == 409
    await native.set_migration_phase(kb_id, "resume")
    deleted = await client.post(f"/api/knowledge-documents/{restricted_id}/delete")
    assert deleted.status_code == 204, deleted.text
    final = await native.prepare_replay(kb_id)
    final_docs = final["documents"]
    assert isinstance(final_docs, list)
    deleted_row = next(row for row in final_docs if row["id"] == restricted_id)
    assert deleted_row["status"] == "deleting" and deleted_row["readers"] == []
    await native.set_migration_phase(kb_id, "resume")


async def evaluate_native_baseline(client: AsyncClient, native: NativeKnowledge) -> None:
    """比较真实嵌入检索的来源及原文，基线旧参数不用于新引擎。"""
    kb = await create_kb(client, "原生检索基线")
    url = f"/api/knowledge-bases/{kb['id']}"
    sample = BACKEND_DIR.parent / "frontend/public/knowledge-evaluation-sample.zip"
    with ZipFile(sample, metadata_encoding="gbk") as archive:
        suite = json.loads(archive.read("suite.json"))
        for name in sorted({case["document"] for case in suite["cases"]}):
            uploaded = await client.post(f"{url}/documents", files={"file": (name, archive.read(name))})
            assert uploaded.status_code == 201, uploaded.text
            assert await native.process_next()
            doc = await client.get(f"/api/knowledge-documents/{uploaded.json()['id']}")
            assert doc.json()["searchable"], doc.text
    ranks: list[int] = []
    for case in suite["cases"]:
        result = await client.post(f"{url}/retrieval-test", json={
            "query": case["query"], "top_k": 5, "threshold": native.settings.knowledge_native_similarity_threshold,
        })
        assert result.status_code == 200, result.text
        evidence = re.sub(r"\s+", "", case["evidence"]).casefold()
        rank = next((
            i for i, chunk in enumerate(result.json()["chunks"], start=1)
            if chunk["document_name"] == case["document"]
            and evidence in re.sub(r"\s+", "", chunk["content"]).casefold()
        ), 0)
        ranks.append(rank)
    print("知识库真实模型基线", ranks, "MRR", sum(1 / rank for rank in ranks if rank) / len(ranks))
    assert all(ranks), ranks


async def workspace_slug(app: FastAPI, user_id: UUID) -> str:
    """读取测试用户所在空间的 slug。

    Args:
        app: 测试应用。
        user_id: 用户标识。

    Returns:
        空间 slug。
    """
    async with app.state.database.session_factory() as session:
        slug = await session.scalar(
            select(Workspace.slug)
            .join(WorkspaceMembership, WorkspaceMembership.workspace_id == Workspace.id)
            .where(WorkspaceMembership.user_id == user_id)
        )
    assert isinstance(slug, str)
    return slug


async def create_kb(client: AsyncClient, name: str = "制度库", visibility: str = "workspace") -> dict[str, object]:
    """创建测试知识库。

    Args:
        client: 已登录客户端。
        name: 名称。
        visibility: 可见性。

    Returns:
        响应 JSON。
    """
    response = await client.post(
        "/api/knowledge-bases",
        json={"name": name, "visibility": visibility, "parser_settings": {"chunk_token_size": 128}},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def upload_document(
    client: AsyncClient, kb_id: str, filename: str = "制度.txt", content: bytes = b"EA-KB-TOKEN"
) -> dict[str, object]:
    """上传测试文档。

    Args:
        client: 已登录客户端。
        kb_id: 知识库标识。
        filename: 文件名。
        content: 内容。

    Returns:
        响应 JSON。
    """
    response = await client.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        files={"file": (filename, content, "text/plain")},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def executor_for(app: FastAPI, client: AsyncClient, scope: object) -> ToolExecutor:
    """创建绑定真实运行的工具执行器。

    Args:
        app: 测试应用。
        client: 已登录客户端。
        scope: 当前可信范围。

    Returns:
        工具执行器。
    """
    response = await client.post("/api/conversations", json={"title": "知识库测试"})
    assert response.status_code == 201
    conversation_id = UUID(response.json()["id"])
    runtime = app.state.chat_runtime
    snapshot = await runtime.store.create_run(
        conversation_id,
        RunCreate(content="检索知识库", idempotency_key=uuid4().hex),
        "test",
        scope,
    )
    await runtime.store.begin_run(snapshot.run.id)
    return ToolExecutor(
        app.state.database.session_factory,
        runtime.settings,
        snapshot.run.id,
        app.state.knowledge_service,
    )


async def test_knowledge_permissions_and_private_visibility(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow],
) -> None:
    """空间管理员创建空间库，成员只能建私有库，管理员不能读他人私有库。"""
    app, admin, _ = knowledge_app
    admin_scope = app.state.test_scope
    workspace = await workspace_slug(app, admin_scope.user_id)
    workspace_kb = await create_kb(admin)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as member_client:
        await add_identity(app, member_client, workspace=workspace, role="member")
        listed = await member_client.get("/api/knowledge-bases")
        assert [row["id"] for row in listed.json()] == [workspace_kb["id"]]
        forbidden = await member_client.post(
            "/api/knowledge-bases", json={"name": "成员空间库", "visibility": "workspace"}
        )
        assert forbidden.status_code == 403
        private = await create_kb(member_client, name="成员私有库", visibility="private")

        admin_list = await admin.get("/api/knowledge-bases")
        admin_ids = [row["id"] for row in admin_list.json()]
        assert workspace_kb["id"] in admin_ids
        assert private["id"] not in admin_ids
        assert (await admin.get(f"/api/knowledge-bases/{private['id']}")).status_code == 404
        assert (await member_client.get(f"/api/knowledge-bases/{private['id']}")).status_code == 200
        assert (
            await member_client.post(
                f"/api/knowledge-bases/{workspace_kb['id']}", json={"name": "篡改", "visibility": "workspace"}
            )
        ).status_code == 403
        assert (
            await member_client.post(
                f"/api/knowledge-bases/{workspace_kb['id']}/documents",
                files={"file": ("x.txt", b"x", "text/plain")},
            )
        ).status_code == 403


async def test_direct_answer_does_not_query_available_library(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow],
) -> None:
    """即使有可检索的资料，直接答复也不应触及检索服务。"""
    _, client, fake = knowledge_app
    kb = await create_kb(client)
    await upload_document(client, str(kb["id"]))
    conversation = (await client.post("/api/conversations", json={"title": "改写"})).json()["id"]
    run = await client.post(f"/api/conversations/{conversation}/runs", json={
        "content": "请把「请查收」改得更客气", "idempotency_key": "polish",
    })
    assert run.status_code == 202
    final = await settled(client, run.json()["run"]["id"])
    assert final["run"]["status"] == "completed"
    assert not fake.retrieval_calls


async def create_editor_agent(client: AsyncClient, instructions: str) -> str:
    """绑定已发布的三类技能，核对工具关闭时仍可使用的校对规范。

    Args:
        client: 已登录测试客户端。
        instructions: 用于识别定制助手职责的正文。

    Returns:
        助手标识。
    """
    bindings = []
    for key, content, activation, tools in (
        ("inline_editor", "校对时保留原有分段。", "always", []),
        ("check_stats", "调用统计工具检查行数。", "always", ["get_my_run_stats"]),
        ("style_guide", "需要时加载文风规范。", "on_demand", []),
    ):
        skill = await client.post("/api/skills", json={
            "key": key, "name": key, "visibility": "private", "description": content,
            "content_md": content, "tool_keys": tools, "activation": activation,
        })
        assert skill.status_code == 201, skill.text
        skill_id = skill.json()["id"]
        published = await client.post(f"/api/skills/{skill_id}/publish", json={"version": 1})
        assert published.status_code == 200, published.text
        bindings.append({"id": skill_id, "activation": activation})
    agent = await client.post("/api/agents", json=agent_body(instructions=instructions, skills=bindings))
    assert agent.status_code == 201, agent.text
    return str(agent.json()["id"])


@pytest.mark.parametrize(
    "lookup,tools_enabled", [(False, True), (True, True), (False, False)],
    ids=["channel-capabilities", "web-policy", "web-tools-disabled"],
)
async def test_first_question_and_retrieved_sources_reach_model_in_separate_roles(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow], monkeypatch: pytest.MonkeyPatch,
    lookup: bool, tools_enabled: bool,
) -> None:
    """核对真实 SDK 发送的首问、工具结果与渠道共享入口。

    Args:
        knowledge_app: 隔离数据库及 RAGFlow 替身。
        monkeypatch: 仅替换模型供应商的 HTTP 传输。
        lookup: 模拟模型直接回答或主动查证。
        tools_enabled: 本轮是否允许实际执行工具。
    """
    from langchain_openai import ChatOpenAI

    app, client, ragflow = knowledge_app
    runtime = app.state.chat_runtime
    runtime.settings = runtime.settings.model_copy(update={
        "llm_provider": "openai_compatible", "llm_model": "mimo-v2.6-pro",
        "llm_base_url": "https://local-llm.invalid/v1", "llm_api_key": SecretStr("test-only"),
        "tools_enabled": tools_enabled,
    })
    runtime.provider = DeepSeekProvider(runtime.settings)
    question = "请核对公司年假制度" if lookup else "你可以做些什么"
    document_name = "人事政策归档.txt"
    kb = await create_kb(client)
    await upload_document(client, str(kb["id"]), filename=document_name)
    captured: list[dict[str, Any]] = []

    def transport(request: httpx.Request) -> httpx.Response:
        """按预设顺序返回 SSE，使断言独立于模型对中文问题的理解。"""
        captured.append(json.loads(request.content))
        if lookup and len(captured) == 1:
            return model_response(name=KNOWLEDGE_TOOL, arguments={"query": "年假制度"})
        return model_response("查到了相关条款 [1]。" if lookup else "我可以帮你润色文字。")

    def model(**kwargs: Any) -> ChatOpenAI:
        """保留 MiMo 实际使用的兼容适配器与工具循环。"""
        return ChatOpenAI(**kwargs, http_async_client=AsyncClient(transport=httpx.MockTransport(transport)))

    monkeypatch.setattr("langchain_openai.ChatOpenAI", model)
    instructions = "你负责为编辑部校对标点。"
    if lookup or not tools_enabled:
        payload = {"title": "制度核对" if lookup else "编辑校对"}
        if not tools_enabled:
            payload["agent_profile_id"] = await create_editor_agent(client, instructions)
        conversation = (await client.post("/api/conversations", json=payload)).json()["id"]
        created = await client.post(f"/api/conversations/{conversation}/runs", json={
            "content": question, "idempotency_key": "policy-first",
        })
        assert created.status_code == 202, created.text
        run_id = created.json()["run"]["id"]
    else:
        gateway = ChatGateway(runtime)
        scope = app.state.test_scope
        await gateway.ensure_ready()
        channel_conversation = await gateway.create_conversation(scope, "QQ对话")
        snapshot = await gateway.create_run(scope, channel_conversation, question, "qq-first")
        gateway.schedule(snapshot.run.id, "qq-first")
        run_id = str(snapshot.run.id)
    final = await settled(client, run_id)
    assert final["run"]["status"] == "completed", final
    assert len(captured) == 1 + int(lookup)
    assert len(ragflow.retrieval_calls) == int(lookup)
    first = captured[0]
    if tools_enabled:
        assert KNOWLEDGE_TOOL in {tool["function"]["name"] for tool in first["tools"]}
    else:
        assert not first.get("tools")
        prompt = str(first["messages"][0]["content"])
        assert instructions in prompt and "本次没有可用工具" in prompt
        assert "校对时保留原有分段。" in prompt
        assert "check_stats" not in prompt and "style_guide" not in prompt
        assert "get_my_run_stats" not in prompt
    assert [msg["role"] for msg in first["messages"]] == ["system", "user"]
    assert document_name not in json.dumps(first["messages"], ensure_ascii=False)
    for request in captured:
        users = [msg for msg in request["messages"] if msg["role"] == "user"]
        assert users == [{"role": "user", "content": question}]
    if lookup:
        messages = captured[1]["messages"]
        assert [msg["role"] for msg in messages] == ["system", "user", "assistant", "tool"]
        call = messages[2]["tool_calls"][0]
        assert call["function"]["name"] == KNOWLEDGE_TOOL and messages[3]["tool_call_id"] == call["id"]
        chunk = json.loads(messages[3]["content"])["data"]["chunks"][0]
        assert chunk["document_name"] == document_name and chunk["index"] == 1


async def test_upload_parse_and_tool_retrieval(knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow]) -> None:
    """上传后 PATCH 配置并解析，工具只返回应用侧来源。"""
    app, client, _ = knowledge_app
    scope = app.state.test_scope
    kb = await create_kb(client)
    uploaded = await upload_document(client, str(kb["id"]))
    assert uploaded["status"] == "parsing"

    documents = await client.get(f"/api/knowledge-bases/{kb['id']}/documents")
    assert documents.status_code == 200
    rows = documents.json()
    assert rows[0]["status"] == "ready"
    assert rows[0]["chunk_count"] == 3

    executor = await executor_for(app, client, scope)
    raw = await executor.invoke(KNOWLEDGE_TOOL, {"query": "年假制度", "top_k": 5})
    result = json.loads(raw)
    assert result["ok"] is True
    assert result["data"]["chunks"][0]["document_id"] == rows[0]["id"]
    assert result["data"]["chunks"][0]["document_name"] == "制度.txt"
    assert "ds-" not in raw and "rd-" not in raw
    records = (await client.get(f"/api/runs/{executor.run_id}/tool-calls")).json()
    assert records[0]["tool_name"] == KNOWLEDGE_TOOL
    assert records[0]["days"] is None
    assert "年假制度" in records[0]["result"]
    assert "知识库内容" not in records[0]["result"]
    first = records[0]["source_chunks"][0]
    assert first["index"] == result["data"]["chunks"][0]["index"] == 1
    assert first["content"] == "知识库内容：年假制度"
    repeated = json.loads(await executor.invoke(KNOWLEDGE_TOOL, {"query": "年假制度", "top_k": 5}))
    assert repeated["data"]["chunks"][0]["index"] == 1
    more = json.loads(await executor.invoke(KNOWLEDGE_TOOL, {"query": "其他制度", "top_k": 5}))
    assert more["data"]["chunks"][0]["index"] == 2


async def test_reparse_uses_current_kb_parser_settings(knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow]) -> None:
    """知识库配置更新后，重新解析使用当前配置而不是旧快照。"""
    app, client, fake = knowledge_app
    kb = await create_kb(client)
    uploaded = await upload_document(client, str(kb["id"]))
    updated = await client.post(
        f"/api/knowledge-bases/{kb['id']}",
        json={
            "name": "制度库",
            "description": "",
            "visibility": "workspace",
            "parser_settings": {
                "chunk_token_size": 256,
                "delimiters": ["\n"],
                "overlapped_percent": 0,
                "use_parent_child": False,
                "parent_child_delimiter": "\n",
            },
        },
    )
    assert updated.status_code == 200, updated.text
    reparsed = await client.post(f"/api/knowledge-documents/{uploaded['id']}/parse", json={})
    assert reparsed.status_code == 200, reparsed.text
    assert fake.last_patch is not None
    component = fake.last_patch[CHUNKER_COMPONENT]
    assert isinstance(component, dict)
    assert component["chunk_token_size"] == 256


async def test_other_workspace_cannot_retrieve(knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow]) -> None:
    """其他空间的运行无法检索当前空间知识库。"""
    app, admin, _ = knowledge_app
    await create_kb(admin)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as other:
        other_scope = await add_identity(app, other, role="admin")
        executor = await executor_for(app, other, other_scope)
        result = json.loads(await executor.invoke(KNOWLEDGE_TOOL, {"query": "制度"}))
        assert result["ok"] is False
        assert result["error_code"] == "KNOWLEDGE_ACCESS_DENIED"


async def test_document_file_download_and_permissions(knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow]) -> None:
    """原文件下载走鉴权代理，空间成员可读、异空间与私有库非创建者不可读。"""
    app, admin, _ = knowledge_app
    scope = app.state.test_scope
    workspace = await workspace_slug(app, scope.user_id)
    kb = await create_kb(admin)
    uploaded = await upload_document(admin, str(kb["id"]), content=b"hello kb")
    response = await admin.get(f"/api/knowledge-documents/{uploaded['id']}/file")
    assert response.status_code == 200
    assert response.content == b"hello kb"
    assert "inline" in response.headers["content-disposition"]
    assert response.headers["x-content-type-options"] == "nosniff"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as member:
        await add_identity(app, member, workspace=workspace, role="member")
        assert (await member.get(f"/api/knowledge-documents/{uploaded['id']}/file")).status_code == 200
        private = await create_kb(member, name="成员私有库", visibility="private")
        private_doc = await upload_document(member, str(private["id"]))
        assert (await member.get(f"/api/knowledge-documents/{private_doc['id']}/file")).status_code == 200

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as other:
        await add_identity(app, other, role="admin")
        assert (await other.get(f"/api/knowledge-documents/{uploaded['id']}/file")).status_code == 404
        assert (await admin.get(f"/api/knowledge-documents/{private_doc['id']}/file")).status_code == 404


async def test_download_oversize_is_rejected(knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow]) -> None:
    """超过原文件大小上限时返回 413，不开始传输。"""
    app, client, fake = knowledge_app
    kb = await create_kb(client)
    uploaded = await upload_document(client, str(kb["id"]))
    fake.download_size_override = 10**9
    response = await client.get(f"/api/knowledge-documents/{uploaded['id']}/file")
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "KNOWLEDGE_FILE_TOO_LARGE"


async def test_document_chunks_pagination(knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow]) -> None:
    """分块列表分页返回且不暴露 RAGFlow chunk ID。"""
    app, client, _ = knowledge_app
    kb = await create_kb(client)
    uploaded = await upload_document(client, str(kb["id"]))
    first = await client.get(f"/api/knowledge-documents/{uploaded['id']}/chunks?offset=0&limit=20")
    assert first.status_code == 200
    page = first.json()
    assert page["total"] == 30
    assert len(page["chunks"]) == 20
    assert page["chunks"][0]["content"] == "chunk 0"
    assert "chunk_id" not in first.text
    second = await client.get(f"/api/knowledge-documents/{uploaded['id']}/chunks?offset=20&limit=20")
    assert second.json()["chunks"][0]["content"] == "chunk 20"
    assert len(second.json()["chunks"]) == 10


async def test_retrieval_test_returns_similarity_and_sources(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow],
) -> None:
    """检索测试返回完整来源与相似度，且不泄漏 RAGFlow ID。"""
    app, client, fake = knowledge_app
    kb = await create_kb(client)
    uploaded = await upload_document(client, str(kb["id"]))
    response = await client.post(
        f"/api/knowledge-bases/{kb['id']}/retrieval-test",
        json={"query": "年假制度", "top_k": 3, "threshold": 0.55},
    )
    assert response.status_code == 200, response.text
    assert response.json()["effective_top_k"] == 3
    chunks = response.json()["chunks"]
    assert chunks[0]["document_id"] == uploaded["id"]
    assert chunks[0]["similarity"] == 0.9
    assert chunks[0]["positions"] == [1]
    assert "ds-" not in response.text and "rd-" not in response.text
    dataset_id = next(iter(fake.datasets))
    assert fake.last_retrieve == ([dataset_id], "年假制度", 3, 0.55)


async def test_reparse_all_documents(knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow]) -> None:
    """批量重解析先同步知识库配置，再一次性提交全部远程文档。"""
    app, client, fake = knowledge_app
    kb = await create_kb(client)
    uploaded = await upload_document(client, str(kb["id"]))
    dataset_id = next(iter(fake.datasets))
    remote_id = next(iter(fake.datasets[dataset_id]["docs"]))
    fake.applied.clear()
    fake.parse_calls.clear()
    response = await client.post(f"/api/knowledge-bases/{kb['id']}/reparse-documents")
    assert response.status_code == 200, response.text
    assert fake.applied == [dataset_id]
    assert fake.parse_calls == [(dataset_id, [remote_id])]
    assert response.json()[0]["status"] == "ready"
    async with app.state.database.session_factory() as session:
        doc = await session.get(KnowledgeDocument, UUID(uploaded["id"]))
        assert doc is not None
        component = doc.parse_config[CHUNKER_COMPONENT]
        assert component["chunk_token_size"] == 128


async def test_list_bases_returns_statistics(knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow]) -> None:
    """列表与详情返回实时文档数和 chunk 数。"""
    app, client, _ = knowledge_app
    kb = await create_kb(client)
    await upload_document(client, str(kb["id"]))
    await client.get(f"/api/knowledge-bases/{kb['id']}/documents")
    listed = await client.get("/api/knowledge-bases")
    row = next(item for item in listed.json() if item["id"] == kb["id"])
    assert row["document_count"] == 1
    assert row["chunk_count"] == 3
    detail = await client.get(f"/api/knowledge-bases/{kb['id']}")
    assert detail.json()["document_count"] == 1
    assert detail.json()["chunk_count"] == 3


async def test_upload_validation_delete_and_dataset_cleanup(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow],
) -> None:
    """不支持的类型被拒绝，删除文档和知识库会同步清理替代服务。"""
    app, client, fake = knowledge_app
    kb = await create_kb(client)
    bad = await client.post(
        f"/api/knowledge-bases/{kb['id']}/documents",
        files={"file": ("bad.exe", b"x", "application/octet-stream")},
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "KNOWLEDGE_FILE_TYPE"

    uploaded = await upload_document(client, str(kb["id"]))
    deleted = await client.post(f"/api/knowledge-documents/{uploaded['id']}/delete")
    assert deleted.status_code == 204
    assert (await client.get(f"/api/knowledge-bases/{kb['id']}/documents")).json() == []

    removed = await client.post(f"/api/knowledge-bases/{kb['id']}/delete")
    assert removed.status_code == 204
    assert fake.datasets == {}
    assert (await client.get("/api/knowledge-bases")).json() == []



async def test_native_only_hides_legacy_library_without_copying(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow],
) -> None:
    """已有库和文档保留原记录，纯原生 API 拒绝旧库及原件入口。"""
    app, client, fake = knowledge_app
    old = await create_kb(client, "旧库归档")
    doc = await upload_document(client, str(old["id"]), "只留在旧引擎.txt")
    trial = await create_kb(client, "试切中的旧库")
    native = await create_kb(client, "可用原生库")
    async with app.state.database.session_factory.begin() as session:
        converted = await session.get(KnowledgeBase, UUID(str(native["id"])))
        staged = await session.get(KnowledgeBase, UUID(str(trial["id"])))
        assert converted is not None and staged is not None
        converted.backend = staged.backend = "native"
        staged.migration_phase = "replay_legacy"

    scope = app.state.test_scope
    executor = await executor_for(app, client, scope)
    assert json.loads(await executor.invoke(KNOWLEDGE_TOOL, {"query": "旧引擎", "kb_ids": [old["id"]]}))["ok"]
    settings = app.state.settings
    settings.knowledge_legacy_enabled = False
    settings.knowledge_native_enabled = True
    listing = await client.get("/api/knowledge-bases")
    assert [row["id"] for row in listing.json()] == [native["id"]]
    for suffix in ("", "/documents", "/documents/page"):
        assert (await client.get(f"/api/knowledge-bases/{old['id']}{suffix}")).status_code == 404
    assert (await client.get(f"/api/knowledge-documents/{doc['id']}/file")).status_code == 404
    search = await client.post(f"/api/knowledge-bases/{old['id']}/retrieval-test", json={"query": "旧引擎"})
    assert search.status_code == 404
    audit = await client.get(f"/api/runs/{executor.run_id}/tool-calls")
    assert audit.json()[0]["source_chunks"] == []
    async with app.state.database.session_factory() as session:
        archived = await session.get(KnowledgeDocument, UUID(str(doc["id"])))
        assert archived is not None and archived.object_key is None and archived.ragflow_document_id
        assert fake.datasets


async def test_document_page_search_filters_and_permissions(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow],
) -> None:
    """在真实数据库校验分页稳定性和可见范围，隐去受限文件的筛选项。"""
    app, admin, _ = knowledge_app
    owner_id = app.state.test_scope.user_id
    slug = await workspace_slug(app, owner_id)
    kb_id = str((await create_kb(admin))["id"])
    url = f"/api/knowledge-bases/{kb_id}/documents"
    for filename in ("制度_ABC.tXt", "制度甲abc.docx", "内部数据.csv"):
        await upload_document(admin, kb_id, filename)
    private = await admin.post(url, files={"file": ("制度底价.xlsx", b"private", "text/plain")}, data={
        "readers": json.dumps({"user_ids": [str(owner_id)]}),
    })
    assert private.status_code == 201, private.text
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as reader:
        await add_identity(app, reader, workspace=slug)
        first = await reader.get(url + "/page", params={"limit": 2})
        second = await reader.get(url + "/page", params={"limit": 2, "offset": 2})
        assert first.status_code == second.status_code == 200, first.text
        assert first.json()["total"] == second.json()["total"] == 3
        assert first.json()["file_types"] == ["CSV", "DOCX", "TXT"]
        assert first.json()["statuses"] == ["parsing"] and first.json()["has_pending"] is True
        all_visible = first.json()["items"] + second.json()["items"]
        assert len(all_visible) == 3 == len({item["id"] for item in all_visible})
        assert {item["name"] for item in all_visible} == {"制度_ABC.tXt", "制度甲abc.docx", "内部数据.csv"}
        search = await reader.get(url + "/page", params={"q": " _abc ", "status": "parsing"})
        assert search.json()["total"] == 1
        assert [item["name"] for item in search.json()["items"]] == ["制度_ABC.tXt"]
        file_type = await reader.get(url + "/page", params={"file_type": "txt"})
        assert file_type.json()["total"] == 1 and file_type.json()["items"][0]["name"] == "制度_ABC.tXt"
        literal = await reader.get(url + "/page", params={"q": "%"})
        assert literal.json()["total"] == 0 and literal.json()["items"] == []
        filtered = await reader.get(url + "/page", params={"file_type": "XLSX"})
        assert filtered.json()["total"] == 0 and "XLSX" not in filtered.json()["file_types"]
        ready = await reader.get(url + "/page", params={"status": "ready"})
        assert ready.json()["total"] == 0 and ready.json()["statuses"] == ["parsing"]
        admin_page = await admin.get(url + "/page", params={"q": "底价"})
        assert admin_page.json()["total"] == 1 and "XLSX" in admin_page.json()["file_types"]
        assert (await reader.get(url + "/page", params={"limit": 101})).status_code == 422
        assert len((await reader.get(url)).json()) == 3


async def test_restricted_documents_in_shared_library(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow],
) -> None:
    """同库不同成员的列表、统计、问答、分块与原件按授权隔离。"""
    app, admin, fake = knowledge_app
    owner = app.state.test_scope
    slug = await workspace_slug(app, owner.user_id)
    kb = await create_kb(admin)
    kid = UUID(str(kb["id"]))
    base = f"/api/knowledge-bases/{kid}"
    await upload_document(admin, str(kid), "共享制度.txt")
    async with (
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as reader,
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as observer,
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as outsider,
    ):
        reader_scope = await add_identity(app, reader, workspace=slug)
        await add_identity(app, observer, workspace=slug, role="admin")
        outside_scope = await add_identity(app, outsider, role="admin")
        file = {"file": ("底价.txt", b"QA-SECRET", "text/plain")}
        empty = await admin.post(base + "/documents", files=file, data={"readers": ""})
        assert empty.status_code == 422
        invalid = await admin.post(base + "/documents", files=file, data={
            "readers": json.dumps({"user_ids": [str(owner.user_id), str(outside_scope.user_id)]})
        })
        assert invalid.status_code == 422
        members = await admin.get(base + "/access-members")
        assert str(reader_scope.user_id) in {m["id"] for m in members.json()}
        assert str(outside_scope.user_id) not in {m["id"] for m in members.json()}
        assert (await reader.get(base + "/access-members")).status_code == 403

        async def restricted_upload(name: str, users: list[UUID]) -> str:
            """通过上传路由设置初始授权，返回本地文档标识。"""
            r = await admin.post(base + "/documents", files={"file": (name, b"QA-SECRET", "text/plain")}, data={
                "readers": json.dumps({"user_ids": [str(user) for user in users]})
            })
            assert r.status_code == 201, r.text
            assert r.json()["restricted"] is True
            return str(r.json()["id"])

        doc_id = await restricted_upload("底价.txt", [owner.user_id, reader_scope.user_id])
        await restricted_upload("其他受限资料.txt", [owner.user_id])
        path = f"/api/knowledge-documents/{doc_id}"
        async with app.state.database.session_factory() as session:
            local = await session.get(KnowledgeBase, kid)
            doc = await session.get(KnowledgeDocument, UUID(doc_id))
            assert local is not None and doc is not None
            assert local.ragflow_dataset_id and local.restricted_dataset_id and doc.ragflow_document_id
            assert local.ragflow_dataset_id != local.restricted_dataset_id
            shared_id, restricted_id, remote_id = (
                local.ragflow_dataset_id, local.restricted_dataset_id, doc.ragflow_document_id
            )
            assert local.embedding_model == "original-model"
            assert fake.datasets[shared_id]["embedding_model"] == fake.datasets[restricted_id]["embedding_model"]
        assert len(fake.datasets) == 2
        assert (await reader.get(path + "/file")).content == b"QA-SECRET"
        assert (await reader.get(path + "/chunks")).status_code == 200
        assert (await reader.get(path)).status_code == 200
        assert (await reader.post(path + "/readers", json={"user_ids": []})).status_code == 403
        assert (await outsider.get(path + "/file")).status_code == 404
        assert (await observer.get(path + "/file")).status_code == 404
        assert (await observer.get(path + "/chunks")).status_code == 404
        assert (await observer.get(path)).status_code == 404
        assert (await observer.get(base)).json()["document_count"] == 1
        assert [d["name"] for d in (await observer.get(base + "/documents")).json()] == ["共享制度.txt"]

        # 即使远端忽略文档过滤，也不能把同一受限数据集的其他正文送给 Agent。
        fake.ignore_document_filter = True
        executor = await executor_for(app, reader, reader_scope)
        fake.retrieval_calls.clear()
        result = json.loads(await executor.invoke(KNOWLEDGE_TOOL, {"query": "底价"}))
        assert result["ok"] is True
        assert {c["document_name"] for c in result["data"]["chunks"]} == {"共享制度.txt", "底价.txt"}
        assert fake.retrieval_calls == [([shared_id], None), ([restricted_id], [remote_id])]

        agent = ChatAgentExecutor(executor.factory, executor.settings, executor.run_id)
        progress = {"source_call_id": result["audit_id"], "message": "查询命中共享资料及一份受限资料。"}
        assert json.loads(await agent.invoke("report_progress", progress))["ok"]
        grant = await admin.post(path + "/readers", json={"user_ids": [str(owner.user_id)]})
        assert grant.status_code == 200
        assert (await reader.get(path + "/file")).status_code == 404
        fake.retrieval_calls.clear()
        calls = (await reader.get(f"/api/runs/{executor.run_id}/tool-calls")).json()
        assert [chunk["document_name"] for chunk in calls[0]["source_chunks"]] == ["共享制度.txt"]
        assert [chunk["document_name"] for chunk in json.loads(calls[0]["result"])["chunks"]] == ["共享制度.txt"]
        assert next(call for call in calls if call["tool_name"] == "report_progress")["result"] is None
        retry = await reader.post(base + "/retrieval-test", json={"query": "底价"})
        assert [c["document_name"] for c in retry.json()["chunks"]] == ["共享制度.txt"]
        assert fake.retrieval_calls == [([shared_id], None)]
    deleted = await admin.post(base + "/delete")
    assert deleted.status_code == 204 and fake.datasets == {}


async def test_retrieval_includes_readable_libraries_after_twentieth(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow],
) -> None:
    """覆盖超过单次请求容量的授权库，并验证私有库从未进入请求。"""
    app, admin, fake = knowledge_app
    scope = app.state.test_scope
    ids = [UUID(str((await create_kb(admin, name=f"制度库 {i + 1}"))["id"])) for i in range(21)]
    selected = max(ids)
    await upload_document(admin, str(selected), "唯一相关文档.txt")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as member:
        member_scope = await add_identity(app, member, workspace=await workspace_slug(app, scope.user_id))
        hidden = await create_kb(member, "同名私有制度", "private")
        await upload_document(member, str(hidden["id"]), "私有文档.txt")
        service = app.state.knowledge_service
        fake.retrieval_calls.clear()
        result = await service.retrieve(scope, KnowledgeSearchArgs(query="唯一相关"))
        assert [row.document_name for row in result.chunks] == ["唯一相关文档.txt"]
        assert [len(batch) for batch, _ in fake.retrieval_calls] == [20, 1]
        assert all(doc_ids is None for _, doc_ids in fake.retrieval_calls)
        assert member_scope.user_id != scope.user_id
