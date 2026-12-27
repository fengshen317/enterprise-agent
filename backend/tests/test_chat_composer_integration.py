"""验证问答输入框的真实数据库权限、版本快照和手动摘要事务。"""

import asyncio
import json
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete

from app.models.config import IntegrationConfig
from app.models.conversation import Run
from tests.auth_helpers import add_identity
from tests.test_agent_workbench_integration import agent_body, workspace_slug
from tests.test_chat_integration import ControlledProvider, new_conversation, settled, submit
from tests.test_chat_integration import chat as chat
from tests.test_personal_models import BASE, DRAFT

pytestmark = pytest.mark.integration


async def test_composer_scoped_choices_and_attachment_snapshot(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider], tmp_path: Path,
) -> None:
    """本轮选择不改变账号默认，并在普通、附件提交及幂等重试中执行同一权限限制。"""
    app, client, _ = chat
    scope = app.state.test_scope
    app.state.settings.integration_config_key_file = tmp_path / "test-composer.key"
    models = await client.post(BASE, json={**DRAFT, "make_default": False})
    assert models.status_code == 201, models.text
    model = models.json()["profiles"][0]["id"]
    try:
        skill = await client.post("/api/skills", json={
            "name": "逐项校对", "key": "check_items", "visibility": "private",
            "content_md": "逐项核实来源", "activation": "on_demand", "tool_keys": [],
        })
        assert skill.status_code == 201, skill.text
        skill_id = skill.json()["id"]
        choices = "/api/chat/composer-options"
        initial = (await client.get(choices)).json()
        assert not initial["skills"]
        assert initial["knowledge_available"] is False
        assert (await client.post(f"/api/skills/{skill_id}/publish", json={"version": 1})).status_code == 200
        assert (await client.get(choices)).json()["skills"] == [{"key": skill_id, "name": "逐项校对"}]
        agent = await client.post("/api/agents", json=agent_body())
        assert agent.status_code == 201
        assert not (await client.get(choices, params={"agent_profile_id": agent.json()["id"]})).json()["skills"]
        selection = {"model": model, "skills": [skill_id]}
        slug = await workspace_slug(app, scope.workspace_id)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://member") as other:
            await add_identity(app, other, workspace=slug)
            assert not (await other.get(choices)).json()["skills"]
            foreign = await new_conversation(other)
            for rejected in (selection, {"model": model}, {"connectors": ["unbound"]}):
                response = await other.post(f"/api/conversations/{foreign}/runs", json={
                    "idempotency_key": "denied", "content": "测试", "selection": rejected,
                })
                assert response.status_code >= 400
            assert not (await other.get(f"/api/conversations/{foreign}/messages")).json()["items"]
        conversation = await new_conversation(client)
        base = f"/api/conversations/{conversation}"
        form = {"content": "校对附件", "idempotency_key": "same", "selection": json.dumps(selection)}
        files = {"files": ("note.txt", "资料".encode(), "text/plain")}
        submitted = await client.post(base + "/runs/attachments", data=form, files=files)
        assert submitted.status_code == 202, submitted.text
        run = submitted.json()["run"]
        assert run["model"] == DRAFT["model_id"]
        assert (await settled(client, run["id"]))["run"]["status"] == "completed"
        assert not (await client.get(BASE)).json()["profiles"][0]["active"]
        assert (await client.get(base + "/context")).json()["model"] == model
        assert (await client.get(base + "/messages")).json()["items"][0]["selected_resources"] == ["逐项校对"]
        async with app.state.database.session_factory() as session:
            stored = await session.get(Run, UUID(run["id"]))
            assert stored and stored.agent_snapshot["skills"][0]["activation"] == "always"
        assert (await client.post(base + "/runs/attachments", data=form, files=files)).json()["run"]["id"] == run["id"]
        conflict = await client.post(base + "/runs/attachments", data={**form, "selection": "{}"}, files=files)
        assert conflict.status_code == 409
    finally:
        async with app.state.database.session_factory.begin() as session:
            await session.execute(delete(IntegrationConfig).where(
                IntegrationConfig.key == "personal-model:" + model, IntegrationConfig.updated_by == scope.user_id,
            ))


async def test_manual_compression_preserves_history_and_detects_interleaved_run(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider],
) -> None:
    """手动压缩可立即执行，保留原文，且拒绝覆盖模型调用期间更新的对话。"""
    _, client, provider = chat
    conversation = await new_conversation(client)
    base = f"/api/conversations/{conversation}"
    first = await submit(client, conversation, "第一条可压缩问题")
    await settled(client, first["run"]["id"])
    before = (await client.get(base + "/context")).json()
    messages = (await client.get(base + "/messages")).json()
    assert before["can_compress"] and before["characters"] == sum(len(item["content"]) for item in messages["items"])
    provider.mode = "summary_wait"
    compression = asyncio.create_task(client.post(base + "/context/compress", json={}))
    async with asyncio.timeout(10):
        await provider.summary_received.wait()
        second = await submit(client, conversation, "新一轮", "second")
        await settled(client, second["run"]["id"])
        provider.release.set()
        assert (await compression).status_code == 409
    provider.mode = "success"
    success = await client.post(base + "/context/compress", json={})
    assert success.status_code == 200, success.text
    assert not success.json()["can_compress"] and success.json()["summary_version"] == 1
    assert success.json()["characters"] < before["characters"]
    after = (await client.get(base + "/messages")).json()["items"]
    assert len(after) == 4 and after[:2] == messages["items"]
    assert (await client.post(base + "/context/compress", json={})).json()["summary_version"] == 1
