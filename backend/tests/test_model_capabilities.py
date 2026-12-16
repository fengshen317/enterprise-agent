"""企业默认模型、库级覆盖与归属的真实数据库回归。"""

from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import delete

from app.models.config import IntegrationConfig
from app.models.knowledge import KnowledgeBase
from app.services.image_understanding import Transcription
from app.services.knowledge_native import NativeKnowledge
from tests.test_document_control_integration import prepare_revisions
from tests.test_knowledge_integration import FakeRagflow
from tests.test_knowledge_integration import knowledge_app as knowledge_app


@pytest.mark.integration
async def test_capability_binding(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """企业选择校验能力，冻结解析档案并验证禁用后不再下发。"""
    app, client, _ = knowledge_app
    app.state.settings.integration_config_key_file = tmp_path / "image.key"
    app.state.settings.system_admin_username = (await client.get("/api/auth/me")).json()["user"]["username"]
    _, kb_id, _ = await prepare_revisions(app, app.state.test_scope, name=uuid4().hex)
    app.state.knowledge_service.native = NativeKnowledge(
        app.state.database.session_factory,
        app.state.knowledge_service.settings,
        None,
        None,
    )
    base = "/api/admin/model-capabilities"
    try:
        created = await client.put(
            "/api/admin/media-models",
            json={
                "url": "https://example.org/v1",
                "model": "example-image",
                "kind": "视觉",
                "api_key": "test-key",
            },
        )
        assert created.status_code == 200, created.text
        result = await client.get(base)
        assert result.status_code == 200, result.text
        identifier = result.json()["options"][0]["id"]
        assert (await client.put(base, json={"role": "multimodal", "profile": identifier})).status_code == 200
        assert "ocr" in result.json()["options"][0]["roles"]
        assert (await client.put(base, json={"role": "vision", "profile": identifier})).status_code == 200
        options = await client.get("/api/knowledge/visual-options")
        assert options.status_code == 200, options.text
        assert identifier in options.text
        sample = BytesIO()
        Image.new("RGB", (64, 64)).save(sample, format="PNG")
        monkeypatch.setattr(
            "app.services.image_understanding.understand",
            lambda path, policy, model, deadline: Transcription(text=model.model),
        )
        preview = await client.post(
            f"/api/knowledge-bases/{kb_id}/image-preview",
            files={"image": ("test.png", sample.getvalue(), "image/png")},
            data={"role": "vision", "policy": '{"mode":"smart","vision":"' + identifier + '"}'},
        )
        assert preview.status_code == 200, preview.text
        assert preview.json()["text"] == "example-image"
        assert "example.org" not in options.text and "test-key" not in options.text
        data = {
            "max_chunk_characters": 512,
            "long_span_overlap_characters": 64,
            "image_policy": {"mode": "smart", "vision": uuid4().hex},
        }
        url = f"/api/knowledge-bases/{kb_id}/native-parse-settings"
        assert (await client.patch(url, json=data)).status_code == 422
        data["image_policy"] = {"mode": "smart"}
        saved = await client.patch(url, json=data)
        assert saved.status_code == 200, saved.text
        async with app.state.database.session_factory() as session:
            library = await session.get(KnowledgeBase, kb_id)
            snapshot = await app.state.knowledge_service._native_config_snapshot(library)
        assert snapshot["image_policy"]["vision"] == identifier
        assert "test-key" not in str(snapshot)
        assert (await client.put(base, json={"role": "vision", "profile": None})).status_code == 200
        assert (await client.patch(url, json=data)).status_code == 422
    finally:
        async with app.state.database.session_factory.begin() as session:
            await session.execute(
                delete(IntegrationConfig).where(IntegrationConfig.updated_by.in_(app.state.test_users))
            )
