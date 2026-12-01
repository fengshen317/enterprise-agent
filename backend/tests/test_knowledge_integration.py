"""真实 PostgreSQL 下的知识库权限、文档状态与检索工具验收。"""

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import select

from app.agents.provider import ChatHistory, DeepSeekProvider
from app.channels.runtime import ChatGateway
from app.core.config import Settings
from app.core.errors import ApplicationError
from app.main import create_app
from app.models.identity import Workspace, WorkspaceMembership
from app.models.knowledge import KnowledgeBase, KnowledgeDocument
from app.schemas.chat import RunCreate
from app.schemas.knowledge import CHUNKER_COMPONENT, KNOWLEDGE_TOOL, KnowledgeSearchArgs
from app.services.chat_agent import ChatAgentExecutor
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
        self, name: str, parser_id: str, parse_type: int, embedding_model: str = "", language: str = ""
    ) -> DatasetInfo:
        """创建内存 dataset。

        Args:
            name: 名称。
            parser_id: 解析器。
            parse_type: 解析类型。
            embedding_model: embedding 模型。
            language: 语言。

        Returns:
            dataset 信息。
        """
        dataset_id = "ds-" + uuid4().hex
        config = self.default_config()
        self.datasets[dataset_id] = {
            "name": name, "parser_config": config, "docs": {}, "embedding_model": embedding_model or "original-model"
        }
        return DatasetInfo(dataset_id=dataset_id, parser_config=config)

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
        return [
            DocumentInfo(
                document_id=document_id,
                name=str(item["name"]),
                status="COMPLETED",
                chunk_count=3,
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
