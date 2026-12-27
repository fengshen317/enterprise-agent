"""长期记忆的 PostgreSQL 隔离、运行审计及上下文验收。"""

import asyncio
import json
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI

from app.models.conversation import ChatMemory
from app.models.identity import WorkspaceMembership
from app.schemas.chat import RunCreate
from app.schemas.chat_memory import MAX_ACTIVE
from app.services.chat_memory import fit_prompt
from tests.auth_helpers import add_identity
from tests.test_agent_workbench_integration import workspace_slug
from tests.test_chat_integration import ControlledProvider, new_conversation, settled, submit, summary_state
from tests.test_chat_integration import chat as chat

pytestmark = pytest.mark.integration
Fixture = tuple[FastAPI, httpx.AsyncClient, ControlledProvider]
ROOT = "/api/chat/memories"
LIBRARY = "/api/conversation-library"


async def create_memory(client: httpx.AsyncClient, content: str, project: str | None = None) -> dict:
    """按明确选择的范围保存一条记忆。"""
    response = await client.post(ROOT, json={"content": content, "project_id": project})
    assert response.status_code == 201, response.text
    return dict(response.json())


async def project_dialog(client: httpx.AsyncClient, project: str) -> str:
    """确认从项目发起的新对话已经归类。"""
    result = await client.post("/api/conversations", json={"title": "测试对话", "project_id": project})
    assert result.status_code == 201
    return str(result.json()["id"])


async def test_project_personal_isolation_and_history(chat: Fixture) -> None:
    """跨会话读取本人记忆，项目变更立即生效；摘要和运行轨迹不固化记忆正文。"""
    _, client, provider = chat
    a, b = [(await client.post(f"{LIBRARY}/projects", json={"name": name})).json()["id"]
            for name in ("早会", "销售")]
    personal = await create_memory(client, "称呼我为甲同学")
    note = await create_memory(client, "早会代号溪流，用三列展示", a)
    await create_memory(client, "销售代号长风", b)
    conversation = await project_dialog(client, a)
    other = await project_dialog(client, a)
    result = (await client.get(ROOT, params={"conversation_id": conversation})).json()
    assert result["project_id"] == a and result["project_name"] == "早会"
    assert {i["id"] for i in result["items"]} == {personal["id"], note["id"]}
    assert (await client.get(ROOT, params={"conversation_id": conversation, "project_id": b})).status_code == 422
    for current in (conversation, other):
        run = (await submit(client, current, "生成一个标题"))["run"]["id"]
        message = (await settled(client, run))["message"]
        refs = message["memory_refs"]
        assert [entry["id"] for entry in refs] == [note["id"], personal["id"]]
        assert all("content" not in ref for ref in refs)
        context = str(provider.histories[-1])
        assert "甲同学" in context and "溪流" in context and "长风" not in context
        assert provider.histories[-1][-1] == ("user", "生成一个标题")
        page = (await client.get(f"/api/conversations/{current}/messages")).json()
        assert page["project_id"] == a and page["project_name"] == "早会"
        assert page["items"][-1]["memory_refs"] == refs and "溪流" not in str(page)
        trace = await client.get(f"/api/runs/{run}/trace")
        assert trace.status_code == 200 and "溪流" not in str(trace.json())
    await client.patch(f"{LIBRARY}/conversations/{other}", json={"project_id": b})
    assert (await client.get(f"/api/conversations/{other}/messages")).json()["project_id"] == b
    await settled(client, (await submit(client, other, "项目代号", "move"))["run"]["id"])
    assert "长风" in str(provider.histories[-1]) and "溪流" not in str(provider.histories[-1])
    # 用户切换项目后，旧对话的回答格式不应夹在新项目偏好和本次问题之间。
    assert "长风" in provider.histories[-1][-2][1]
    assert provider.histories[-1][-1] == ("user", "项目代号")
    plain = await new_conversation(client)
    await settled(client, (await submit(client, plain))["run"]["id"])
    assert "甲同学" in str(provider.histories[-1]) and "溪流" not in str(provider.histories[-1])
    assert "长风" not in str(provider.histories[-1])


async def test_turn_pause_files_idempotency_and_regeneration(chat: Fixture) -> None:
    """跳过本轮、排除单条及重答都不改默认偏好，附件通路也遵守相同选择。"""
    _, client, provider = chat
    first = await create_memory(client, "默认使用千克")
    await create_memory(client, "称呼我为阿光")
    conversation = await new_conversation(client)
    path = f"/api/conversations/{conversation}/runs"
    body = {"content": "整理材料", "idempotency_key": "pause", "memory": {"enabled": False}}
    run = (await client.post(path, json=body)).json()["run"]["id"]
    skipped = (await settled(client, run))["message"]
    assert skipped["memory_refs"] == [] and skipped["memory_skipped"] == "paused"
    assert "阿光" not in str(provider.histories[-1])
    assert (await client.post(path, json=body)).json()["run"]["id"] == run
    assert (await client.post(path, json={**body, "memory": {}})).status_code == 409
    form = {"content": "解释文件", "idempotency_key": "upload",
            "memory": json.dumps({"excluded_ids": [first["id"]]})}
    result = await client.post(path + "/attachments", data=form, files={"files": ("a.txt", b"hello", "text/plain")})
    assert result.status_code == 202, result.text
    reply = await settled(client, result.json()["run"]["id"])
    assert len(reply["message"]["memory_refs"]) == 1
    assert "千克" not in str(provider.histories[-1]) and "阿光" in str(provider.histories[-1])
    assert "阿光" in provider.histories[-1][-2][1]
    rewrite = await client.post(path, json={
        "content": "整理材料", "idempotency_key": "rewrite", "regenerate_from": run,
    })
    assert (await settled(client, rewrite.json()["run"]["id"]))["message"]["memory_refs"] == []
    assert "阿光" not in str(provider.histories[-1])
    answer = await settled(client, (await submit(client, conversation, key="reset"))["run"]["id"])
    assert len(answer["message"]["memory_refs"]) == 2


async def test_owner_privacy_and_crud(chat: Fixture) -> None:
    """同空间其他人及跨空间请求不能管理本人的偏好，编辑、禁用和删除均持久化。"""
    app, client, provider = chat
    project = (await client.post(f"{LIBRARY}/projects", json={"name": "仅本人"})).json()["id"]
    cid = await project_dialog(client, project)
    saved = await create_memory(client, "  按自然周统计  ")
    assert saved["content"] == "按自然周统计"
    path = f"{ROOT}/{saved['id']}"
    assert (await client.post(ROOT, json={"content": "按自然周统计"})).status_code == 409
    for text in ("  ", "长" * 401, "我的密码是 abc12345", "API_KEY=sk-test-example-1234567890"):
        rejected = await client.post(ROOT, json={"content": text})
        assert rejected.status_code == 422
        if text.strip():
            assert text not in rejected.text
    assert (await client.post(ROOT, json={"content": "越权", "user_id": str(uuid4())})).status_code == 422
    slug = await workspace_slug(app, app.state.test_scope.workspace_id)
    for workspace in (slug, None):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://other") as other:
            await add_identity(app, other, workspace=workspace)
            assert (await other.get(ROOT)).json()["items"] == []
            for params in ({"conversation_id": cid}, {"project_id": project}):
                assert (await other.get(ROOT, params=params)).status_code == 404
            assert (await other.post(ROOT, json={"content": "越权", "project_id": project})).status_code == 404
            assert (await other.patch(path, json={"version": 1, "enabled": False})).status_code == 404
            assert (await other.delete(path, params={"version": 1})).status_code == 404
            run = await submit(other, await new_conversation(other))
            assert (await settled(other, run["run"]["id"]))["message"]["memory_refs"] == []
            assert "自然周" not in str(provider.histories[-1])
    edit = await client.patch(path, json={"version": 1, "content": "按日历月统计"})
    assert edit.json()["version"] == 2
    assert (await client.patch(path, json={"version": 1, "enabled": False})).status_code == 409
    assert (await client.delete(path, params={"version": 1})).status_code == 409
    for enabled in (False, True):
        result = await client.put(ROOT + "/settings", json={"enabled": enabled})
        assert result.json()["enabled"] is enabled
        assert (await client.get(ROOT)).json()["enabled"] is enabled
        await settled(client, (await submit(client, cid, key=str(enabled)))["run"]["id"])
        assert ("日历月" in str(provider.histories[-1])) is enabled
    await client.patch(path, json={"version": 2, "enabled": False})
    await settled(client, (await submit(client, cid, key="test-disabled"))["run"]["id"])
    assert "日历月" not in str(provider.histories[-1])
    assert (await client.delete(path, params={"version": 3})).status_code == 204
    assert (await client.get(ROOT)).json()["items"] == []
    await settled(client, (await submit(client, await new_conversation(client)))["run"]["id"])
    assert "日历月" not in str(provider.histories[-1])


async def test_same_account_in_two_workspaces(chat: Fixture) -> None:
    """同一登录态切换工作空间，记忆、版本修改和总开关互不影响。"""
    app, client, provider = chat
    owner = app.state.test_scope
    first = await create_memory(client, "东区使用自然日")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://another") as another:
        second_space = (await add_identity(app, another)).workspace_id
    async with app.state.database.session_factory.begin() as session:
        session.add(WorkspaceMembership(workspace_id=second_space, user_id=owner.user_id))
    client.headers["X-Workspace-ID"] = str(second_space)
    result = await client.get(ROOT)
    assert result.status_code == 200 and "no-store" in result.headers["cache-control"]
    assert result.json()["items"] == []
    assert (await client.delete(f"{ROOT}/{first['id']}", params={"version": 1})).status_code == 404
    await create_memory(client, "西区使用班次日")
    run = await submit(client, await new_conversation(client))
    await settled(client, run["run"]["id"])
    assert "西区" in str(provider.histories[-1]) and "东区" not in str(provider.histories[-1])
    assert (await client.put(ROOT + "/settings", json={"enabled": False})).status_code == 200
    client.headers["X-Workspace-ID"] = str(owner.workspace_id)
    library = (await client.get(ROOT)).json()
    assert library["enabled"] and library["items"] == [first]
    run = await submit(client, await new_conversation(client))
    await settled(client, run["run"]["id"])
    assert "东区" in str(provider.histories[-1]) and "西区" not in str(provider.histories[-1])


async def test_memory_is_excluded_from_compression(chat: Fixture) -> None:
    """记忆只在摘要以后拼接，删除后不会从注入层或摘要输入重新混入。"""
    app, client, provider = chat
    app.state.settings.model_context_characters = 1000
    note = await create_memory(client, "标题风格参考清岚")
    conversation = await new_conversation(client)
    first = await submit(client, conversation, "项目代号为 COMPRESS-123。" + "历史背景" * 100)
    await settled(client, first["run"]["id"])
    assert "清岚" in str(provider.histories[-1])
    second = await submit(client, conversation, "继续", "second")
    await settled(client, second["run"]["id"])
    assert provider.summary_calls and "清岚" not in str(provider.summary_calls)
    assert "清岚" in provider.histories[-1][-2][1]
    assert (await summary_state(app, conversation))[1] == 2
    assert (await client.delete(f"{ROOT}/{note['id']}", params={"version": 1})).status_code == 204
    third = await submit(client, conversation, "代号？", "third")
    assert not (await settled(client, third["run"]["id"]))["message"]["memory_refs"]
    assert "清岚" not in str(provider.histories[-1]) and "COMPRESS-123" in str(provider.histories[-1])


async def test_queued_and_non_web_runs(chat: Fixture) -> None:
    """入队后修改或删除的版本不得继续使用，非工作台请求不读取偏好。"""
    app, client, provider = chat
    runtime = app.state.chat_runtime
    scope = app.state.test_scope
    conversation = UUID(await new_conversation(client))
    note = await create_memory(client, "使用内部代号悬崖")
    for index, (scheduled, text_channel) in enumerate(((False, False), (True, False), (False, True))):
        body = RunCreate(content="这是什么", idempotency_key=f"outside-{index}")
        queued = await runtime.create_run(conversation, body, scope, web_memory=index > 0)
        runtime.schedule(queued.run.id, "qa-nonweb", scheduled=scheduled, text_channel=text_channel)
        terminal = await settled(client, str(queued.run.id))
        assert terminal["run"]["status"] == "completed"
        assert not terminal["message"]["memory_refs"]
        assert "悬崖" not in str(provider.histories[-1])
    body = RunCreate(content="分析本周", idempotency_key="queued")
    queued = await runtime.create_run(conversation, body, scope, web_memory=True)
    trace = await client.get(f"/api/runs/{queued.run.id}/trace")
    assert "memory_candidates" not in trace.json()["agent_snapshot"] and "悬崖" not in trace.text
    await client.patch(f"{ROOT}/{note['id']}", json={"version": 1, "content": "使用内部代号海角"})
    await create_memory(client, "使用内部代号晴天")
    runtime.schedule(queued.run.id, "qa-queued")
    terminal = await settled(client, str(queued.run.id))
    assert terminal["run"]["status"] == "completed"
    assert not terminal["message"]["memory_refs"]
    assert "内部代号" not in str(provider.histories[-1])
    second = await runtime.create_run(
        conversation, RunCreate(content="还记得吗", idempotency_key="paused-later"), scope, web_memory=True,
    )
    assert (await client.put(ROOT + "/settings", json={"enabled": False})).status_code == 200
    runtime.schedule(second.run.id, "qa-paused")
    assert not (await settled(client, str(second.run.id)))["message"]["memory_refs"]
    assert "内部代号" not in str(provider.histories[-1])


async def test_save_limits_and_clear_history_reference(chat: Fixture) -> None:
    """两个标签同时点击只写一条，超限可停用，删除后旧消息不能返回正文。"""
    _, client, _ = chat
    responses = await asyncio.gather(*[client.post(ROOT, json={"content": "使用国际单位制"}) for _ in range(2)])
    assert sorted(r.status_code for r in responses) == [201, 409]
    saved = next(r.json() for r in responses if r.status_code == 201)
    for i in range(MAX_ACTIVE - 1):
        await create_memory(client, f"以项目 {i} 为准")
    assert (await client.post(ROOT, json={"content": "补充记忆"})).status_code == 409
    conversation = await new_conversation(client)
    reply = await settled(client, (await submit(client, conversation))["run"]["id"])
    assert len(reply["message"]["memory_refs"]) == MAX_ACTIVE
    assert (await client.delete(f"{ROOT}/{saved['id']}", params={"version": 1})).status_code == 204
    page = (await client.get(f"/api/conversations/{conversation}/messages")).json()
    assert page["items"][-1]["memory_refs"] == reply["message"]["memory_refs"]
    assert "国际单位制" not in str(page)
    await create_memory(client, "补充记忆")


def test_memory_budget_and_data_boundary() -> None:
    """剩余预算不足时整条舍弃，换行和引号不能破坏用户资料的结构。"""
    note = ChatMemory(id=uuid4(), version=2, content='每周"三"展示\n结果')
    other = ChatMemory(id=uuid4(), version=1, content="要点")
    prompt, refs = fit_prompt([note], 1000)
    assert refs[0].version == 2 and json.loads(prompt.split("\n", 1)[1])[0]["内容"] == note.content
    assert fit_prompt([note], len(prompt) - 1) == ("", [])
    assert fit_prompt([note, other], len(prompt))[1] == refs
    assert fit_prompt([other], 0) == ("", [])
