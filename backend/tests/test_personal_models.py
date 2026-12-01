"""真实账号验证个人模型隔离与运行快照，外部模型使用受控传输。"""

from collections.abc import AsyncIterator, Callable
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select

from app.agents.provider import DeepSeekProvider
from app.models.config import IntegrationConfig
from app.models.conversation import Run
from app.schemas.chat import RunCreate
from tests.auth_helpers import add_identity
from tests.test_chat_integration import ControlledProvider, new_conversation, settled
from tests.test_chat_integration import chat as chat

BASE = "/api/me/models"
DRAFT = {
    "name": "我的 MiMo", "provider": "openai_compatible", "base_url": "https://api.xiaomimimo.com/v1",
    "model_id": "fixture-personal", "api_key": "personal-test-secret", "make_default": True,
}


async def test_enterprise_model_pool_permissions_and_run_snapshot(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """管理员开放后成员可选择企业档案，关闭只限制后续提交并保留运行快照。"""
    app, admin, _ = chat
    settings = app.state.settings
    settings.integration_config_key_file = tmp_path / "enterprise-pool.key"
    settings.system_admin_username = (await admin.get("/api/auth/me")).json()["user"]["username"]
    runtime = app.state.chat_runtime
    runtime.provider = DeepSeekProvider(settings)
    captured: list[tuple[str, str]] = []

    async def stream(
        self: DeepSeekProvider, history: list[tuple[str, str]], *, images: tuple[tuple[str, bytes], ...] = (),
        on_preview: Callable[[str], None] | None = None,
    ) -> AsyncIterator[str]:
        """捕获运行实际绑定的模型和测试凭据。"""
        captured.append((self.settings.llm_model, self.settings.llm_api_key.get_secret_value()))
        yield "企业模型已执行"

    monkeypatch.setattr(DeepSeekProvider, "stream", stream)
    models_path = "/api/admin/model-profiles"
    draft = {k: v for k, v in DRAFT.items() if k != "make_default"}
    draft.update(name="企业工作模型", model_id="fixture-enterprise", api_key="fake-corporate-key")
    try:
        created = await admin.post(models_path, json=draft)
        assert created.status_code == 201, created.text
        profile = created.json()
        assert profile["available_to_members"] is False
        assert profile["active"] is False
        profile_id = profile["id"]
        toggle = f"{models_path}/{profile_id}/availability"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://member") as member:
            owner = await add_identity(app, member)
            default = (await member.get(BASE)).json()["shared_default"]
            assert (await member.get(BASE)).json()["enterprise_models"] == []
            assert (await member.patch(toggle, json={"available_to_members": True})).status_code == 403
            conversation = await new_conversation(member)
            path = f"/api/conversations/{conversation}/runs"
            selection = {"model": "enterprise:" + profile_id}
            denied = await member.post(path, json={
                "content": "不能绕过开放设置", "idempotency_key": "before-open", "selection": selection,
            })
            assert denied.status_code == 409 and denied.json()["error"]["code"] == "ENTERPRISE_MODEL_UNAVAILABLE"
            opened = await admin.patch(toggle, json={"available_to_members": True})
            assert opened.status_code == 200, opened.text
            assert opened.json() == {"available_to_members": True}
            listed = await member.get(BASE)
            assert listed.headers["cache-control"] == "no-store"
            assert listed.json()["shared_default"] == default
            assert listed.json()["enterprise_models"] == [
                {"id": profile_id, "name": draft["name"], "model_id": draft["model_id"]},
            ]
            assert draft["api_key"] not in listed.text and draft["base_url"] not in listed.text
            edited = await admin.put(f"{models_path}/{profile_id}", json={**draft, "api_key": None})
            assert edited.json()["available_to_members"] is True

            bare = await member.post(path, json={
                "content": "隔离企业和个人档案", "idempotency_key": "bare-model", "selection": {"model": profile_id},
            })
            assert bare.json()["error"]["code"] == "MODEL_PROFILE_UNAVAILABLE"
            accepted = await member.post(path, json={
                "content": "选择开放模型", "idempotency_key": "enterprise-http", "selection": selection,
            })
            assert accepted.status_code == 202, accepted.text
            assert (await settled(member, accepted.json()["run"]["id"]))["run"]["status"] == "completed"
            context = await member.get(f"/api/conversations/{conversation}/context")
            assert context.json()["model"] == selection["model"]
            snapshot = await runtime.create_run(
                UUID(conversation),
                RunCreate.model_validate({
                    "content": "验证企业模型", "idempotency_key": "enterprise", "selection": selection,
                }),
                owner,
            )
            assert snapshot.run.model == draft["model_id"]
            assert (await admin.patch(toggle, json={"available_to_members": False})).status_code == 200
            assert (await member.get(BASE)).json()["enterprise_models"] == []
            runtime.schedule(snapshot.run.id, "enterprise-pool-test")
            result = await settled(member, str(snapshot.run.id))
            assert result["run"]["status"] == "completed"
            assert captured == [(draft["model_id"], draft["api_key"])] * 2
            assert draft["api_key"] not in str(result)
            rejected = await member.post(path, json={
                "content": "关闭后重试", "idempotency_key": "enterprise-closed", "selection": selection,
            })
            assert rejected.status_code == 409, rejected.text
            assert rejected.json()["error"]["code"] == "ENTERPRISE_MODEL_UNAVAILABLE"
    finally:
        async with app.state.database.session_factory.begin() as session:
            await session.execute(delete(IntegrationConfig).where(
                IntegrationConfig.updated_by.in_(app.state.test_users),
            ))


async def test_personal_models_ownership_and_run_snapshot(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """成员保存与切换仅影响本人，已提交运行在切换后继续使用原配置。"""
    app, client, _ = chat
    settings = app.state.settings
    settings.integration_config_key_file = tmp_path / "personal-model.key"
    config = app.state.config_service
    captured: list[tuple[str, str]] = []

    async def stream(
        self: DeepSeekProvider, history: list[tuple[str, str]], *, images: tuple[tuple[str, bytes], ...] = (),
        on_preview: Callable[[str], None] | None = None,
    ) -> AsyncIterator[str]:
        """观察真实运行入口传入的模型和凭据，不请求收费模型。"""
        captured.append((self.settings.llm_model, self.settings.llm_api_key.get_secret_value()))
        yield "个人模型已执行"

    monkeypatch.setattr(DeepSeekProvider, "stream", stream)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://member") as member:
            owner = await add_identity(app, member)
            assert (await member.get("/api/admin/model-profiles")).status_code == 403
            created = await member.post(BASE, json=DRAFT)
            assert created.status_code == 201, created.text
            assert created.headers["cache-control"] == "no-store"
            assert DRAFT["api_key"] not in created.text
            profile_id = created.json()["profiles"][0]["id"]
            assert created.json()["profiles"][0]["active"]
            assert (await client.get(BASE)).json()["profiles"] == []
            assert (await client.post(f"{BASE}/{profile_id}/activate")).status_code == 404
            edited = {**DRAFT, "api_key": None, "name": "我的工作模型"}
            assert (await client.put(f"{BASE}/{profile_id}", json=edited)).status_code == 404
            assert (await member.put(f"{BASE}/{profile_id}", json={
                **edited, "base_url": "https://api.openai.com/v1",
            })).status_code == 422
            updated = await member.put(f"{BASE}/{profile_id}", json=edited)
            assert updated.status_code == 200, updated.text
            assert DRAFT["api_key"] not in updated.text
            assert [(p["id"], p["name"], p["active"]) for p in updated.json()["profiles"]] == [
                (profile_id, "我的工作模型", True),
            ]
            settings.system_admin_username = (await client.get("/api/auth/me")).json()["user"]["username"]
            assert (await client.post(f"/api/admin/model-profiles/{profile_id}/activate")).status_code == 404
            assert (await member.post(BASE, json={**DRAFT, "base_url": "http://127.0.0.1:8000"})).status_code == 422
            assert (await member.post(BASE, json=DRAFT, headers={"X-CSRF-Token": "wrong"})).status_code == 403
            app.state.chat_runtime.provider = DeepSeekProvider(settings)
            conversation = await new_conversation(member)
            snapshot = await app.state.chat_runtime.create_run(
                UUID(conversation), RunCreate(content="验证个人模型", idempotency_key="personal"), owner,
            )
            assert snapshot.run.model == DRAFT["model_id"]
            # 提交后恢复公共模型，当前轮仍必须使用提交时的个人凭据。
            await member.post(f"{BASE}/follow-shared")
            app.state.chat_runtime.schedule(snapshot.run.id, "personal-model-test")
            result = await settled(member, str(snapshot.run.id))
            assert result["run"]["status"] == "completed", result
            assert captured == [(DRAFT["model_id"], DRAFT["api_key"])]
            async with app.state.database.session_factory() as session:
                row = await session.get(Run, snapshot.run.id)
                assert row and row.model_connection and DRAFT["api_key"] not in row.model_connection
                stored = await session.scalar(select(IntegrationConfig.value).where(
                    IntegrationConfig.key == "personal-model:" + profile_id,
                ))
                assert stored and stored.startswith("fernet:v1:") and DRAFT["api_key"] not in stored
            assert (await config.settings_for_user(owner.user_id)).active_llm_model == settings.active_llm_model
            await member.post(f"{BASE}/{profile_id}/activate")
            settings.integration_config_key_file = tmp_path / "missing.key"
            unavailable = await member.get(BASE)
            assert unavailable.status_code == 503
            assert not settings.integration_config_key_file.exists()
    finally:
        async with app.state.database.session_factory.begin() as session:
            await session.execute(delete(IntegrationConfig).where(
                IntegrationConfig.updated_by.in_(app.state.test_users),
            ))
