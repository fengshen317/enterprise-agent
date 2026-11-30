"""知识库终态、慢上游降级及 RAGFlow 模型管理的真实数据库权限回归。"""

import asyncio
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI

from app.schemas.ragflow_models import TextModelStatus
from app.services.ragflow import DocumentInfo
from app.services.ragflow_models import RagflowModelService
from tests.test_chat_integration import ControlledProvider
from tests.test_chat_integration import chat as chat
from tests.test_knowledge_integration import FakeRagflow, create_kb, upload_document
from tests.test_knowledge_integration import knowledge_app as knowledge_app

pytestmark = pytest.mark.integration


async def test_failed_status_is_exposed_and_slow_refresh_preserves_documents(
    knowledge_app: tuple[FastAPI, httpx.AsyncClient, FakeRagflow], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """解析失败不再停留在解析中，超时也不能把已有文件当成空库。"""
    app, client, fake = knowledge_app
    kb = await create_kb(client)
    doc = await upload_document(client, str(kb["id"]))
    remote_documents = next(iter(fake.datasets.values()))["docs"]
    assert isinstance(remote_documents, dict)
    remote_id = next(iter(remote_documents))
    remote = DocumentInfo(document_id=remote_id, name="file.txt", status="FAILED", progress=0.8, chunk_count=0)
    monkeypatch.setattr(fake, "list_documents", AsyncMock(return_value=[remote]))
    response = await client.get(f"/api/knowledge-bases/{kb['id']}/documents")
    assert response.status_code == 200
    assert response.json()[0]["status"] == "failed"
    assert response.json()[0]["error_code"] == "RAGFLOW_PARSE_FAILED"
    assert response.json()[0]["error_message"]

    cancelled = asyncio.Event()

    async def blocked(dataset_id: str) -> list[DocumentInfo]:
        try:
            await asyncio.sleep(30)
            return []
        finally:
            cancelled.set()

    monkeypatch.setattr("app.services.knowledge.STATUS_REFRESH_TIMEOUT_SECONDS", 0.02)
    monkeypatch.setattr(fake, "list_documents", blocked)
    result = await asyncio.wait_for(client.get(f"/api/knowledge-bases/{kb['id']}/documents"), timeout=2)
    assert result.status_code == 200 and result.json()[0]["id"] == doc["id"]
    assert result.json()[0]["status"] == "failed" and cancelled.is_set()


async def test_ragflow_admin_access_and_text_setup_require_system_administrator(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider],
) -> None:
    """空间管理员不能改部署模型，系统管理员仍需通过实际登录与 CSRF。"""
    app, client, _ = chat
    path = "/api/admin/knowledge-model"
    service = Mock(spec=RagflowModelService)
    service.text_status = AsyncMock(return_value=TextModelStatus(state="needs_model"))
    service.configure_text = AsyncMock(return_value=TextModelStatus(state="ready"))
    app.state.ragflow_model_service = service
    for suffix in ("/access", "/text"):
        assert (await client.get(path + suffix)).status_code == 403
    assert (await client.post(path + "/text")).status_code == 403
    app.state.settings.system_admin_username = (await client.get("/api/auth/me")).json()["user"]["username"]
    app.state.settings.ragflow_ui_port = 9399
    access = await client.get(path + "/access")
    assert access.status_code == 200 and access.json()["local_url"] == "http://127.0.0.1:9399/admin"
    assert access.headers["Cache-Control"] == "no-store"
    assert (await client.get(path + "/text")).json()["state"] == "needs_model"
    csrf = client.headers.pop("X-CSRF-Token")
    assert (await client.post(path + "/text")).status_code == 403
    client.headers["X-CSRF-Token"] = csrf
    configured = await client.post(path + "/text")
    assert configured.status_code == 200 and configured.json()["state"] == "ready"
    service.configure_text.assert_awaited_once_with(app.state.settings)
