"""真实 PostgreSQL、真实登录和 HTTP 接口的项目会话验收。"""

from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.models.conversation import Conversation, ConversationOrganization
from app.models.identity import Workspace, WorkspaceMembership
from tests.auth_helpers import add_identity
from tests.test_chat_integration import ControlledProvider, new_conversation, settled, submit
from tests.test_chat_integration import chat as chat

pytestmark = pytest.mark.integration
PREFIX = "/api/conversation-library"


async def test_project_conversation_lifecycle(chat: tuple[FastAPI, AsyncClient, ControlledProvider]) -> None:
    """验证存量兼容、项目新建、置顶、移动、归档恢复和数据库持久化。"""
    app, client, _ = chat
    old_id = await new_conversation(client)
    old = await client.get(PREFIX + "/conversations", params={"unfiled": True})
    assert old.status_code == 200, old.text
    assert any(item["id"] == old_id and not item["pinned"] for item in old.json()["items"])
    project_response = await client.post(PREFIX + "/projects", json={"name": "知识库项目", "description": "验收资料"})
    assert project_response.status_code == 201, project_response.text
    project_id = project_response.json()["id"]
    edited = await client.patch(
        PREFIX + "/projects/" + project_id, json={"name": "检索验收项目", "description": "更新"},
    )
    assert edited.status_code == 200 and edited.json()["name"] == "检索验收项目"
    created = await client.post("/api/conversations", json={"title": "项目内问答", "project_id": project_id})
    assert created.status_code == 201, created.text
    conversation_id = created.json()["id"]
    updated = await client.patch(PREFIX + "/conversations/" + old_id, json={
        "title": "迁移的旧会话", "project_id": project_id, "pinned": True,
    })
    assert updated.status_code == 200, updated.text
    rows = (await client.get(PREFIX + "/conversations", params={"project_id": project_id, "pinned": True})).json()
    assert rows["total"] == 1 and rows["items"][0]["id"] == old_id
    archived = await client.patch(PREFIX + "/conversations/" + old_id, json={"status": "archived"})
    assert archived.status_code == 200
    active = (await client.get(PREFIX + "/conversations", params={"project_id": project_id})).json()
    assert active["total"] == 1 and active["items"][0]["id"] == conversation_id
    archived_rows = (await client.get(PREFIX + "/conversations", params={"status": "archived"})).json()
    assert archived_rows["total"] == 1 and archived_rows["items"][0]["id"] == old_id
    restored = await client.patch(PREFIX + "/conversations/" + old_id, json={
        "status": "active", "project_id": None, "pinned": False,
    })
    assert restored.status_code == 200
    assert restored.json()["project_id"] is None and not restored.json()["pinned"]
    async with app.state.database.session_factory() as session:
        record = await session.get(Conversation, UUID(old_id))
        organization = await session.get(ConversationOrganization, UUID(conversation_id))
        assert record is not None and record.title == "迁移的旧会话" and record.status == "active"
        assert organization is not None and organization.project_id == UUID(project_id)


async def test_chat_filters_before_pagination(chat: tuple[FastAPI, AsyncClient, ControlledProvider]) -> None:
    """归档不占首页名额，历史仍可直达，恢复后重新参与活跃分页。

    Args:
        chat: 隔离数据库中的应用、已登录客户端和受控模型。
    """
    _, client, _ = chat
    for _ in range(5):
        await new_conversation(client)
    ordered = [item["id"] for item in (await client.get("/api/conversations")).json()]
    assert len(ordered) == 5
    for item_id in ordered[:2]:
        response = await client.patch(f"{PREFIX}/conversations/{item_id}", json={"status": "archived"})
        assert response.status_code == 200

    page = await client.get("/api/conversations", params={"status": "active", "limit": 2})
    assert [item["id"] for item in page.json()] == ordered[2:4]
    tail = await client.get("/api/conversations", params={"status": "active", "offset": 2, "limit": 2})
    assert [item["id"] for item in tail.json()] == ordered[4:]
    archived = await client.get("/api/conversations", params={"status": "archived"})
    assert {item["id"] for item in archived.json()} == set(ordered[:2])
    assert len((await client.get("/api/conversations")).json()) == 5
    assert (await client.get(f"/api/conversations/{ordered[0]}/messages")).status_code == 200
    assert (await client.get("/api/conversations", params={"status": "unknown"})).status_code == 422

    restored = await client.patch(f"{PREFIX}/conversations/{ordered[0]}", json={"status": "active"})
    assert restored.status_code == 200
    current = (await client.get("/api/conversations", params={"status": "active"})).json()
    assert {item["id"] for item in current} == set(ordered) - {ordered[1]}


async def test_content_search_pagination_and_validation(chat: tuple[FastAPI, AsyncClient, ControlledProvider]) -> None:
    """通过问答保存正文，验证搜索、字面量转义、稳定分页和失败回滚。"""
    _, client, _ = chat
    project = (await client.post(PREFIX + "/projects", json={"name": "查询专用项目"})).json()
    ids = []
    for index in range(4):
        response = await client.post("/api/conversations", json={
            "title": f"分页标题 {index}", "project_id": project["id"],
        })
        assert response.status_code == 201
        ids.append(response.json()["id"])
    run = await submit(client, ids[0], "正文证据标识-PG-48cc，比例为 85%_literal")
    await settled(client, run["run"]["id"])
    for query in ("正文证据标识-PG-48cc", "85%_literal", "查询专用项目"):
        response = await client.get(PREFIX + "/conversations", params={"query": query})
        assert response.status_code == 200, response.text
        assert ids[0] in [item["id"] for item in response.json()["items"]]
    no_match = await client.get(PREFIX + "/conversations", params={"query": "%_absent"})
    assert no_match.json()["total"] == 0
    first = (await client.get(PREFIX + "/conversations", params={"limit": 2, "offset": 0})).json()
    second = (await client.get(PREFIX + "/conversations", params={"limit": 2, "offset": 2})).json()
    assert first["total"] == second["total"] == 4
    assert {item["id"] for item in first["items"]}.isdisjoint({item["id"] for item in second["items"]})
    assert {item["id"] for item in first["items"] + second["items"]} == set(ids)
    invalid = await client.post("/api/conversations", json={"title": "不应落库", "project_id": str(uuid4())})
    assert invalid.status_code == 404
    assert (await client.get(PREFIX + "/conversations", params={"query": "不应落库"})).json()["total"] == 0
    for payload in ({"name": "  "}, {"name": "x" * 101}):
        assert (await client.post(PREFIX + "/projects", json=payload)).status_code == 422
    for params in ({"offset": -1}, {"limit": 51}, {"status": "invalid"}):
        assert (await client.get(PREFIX + "/conversations", params=params)).status_code == 422


async def test_cross_user_and_workspace_isolation(chat: tuple[FastAPI, AsyncClient, ControlledProvider]) -> None:
    """同空间成员和其他空间均不能查看或修改私有项目、会话和正文。"""
    app, owner, _ = chat
    project = (await owner.post(PREFIX + "/projects", json={"name": "私有项目标记"})).json()
    conversation_id = await new_conversation(owner)
    async with app.state.database.session_factory() as session:
        workspace = await session.scalar(select(WorkspaceMembership.workspace_id).where(
            WorkspaceMembership.user_id == app.state.test_scope.user_id,
        ))
        assert workspace is not None
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as other:
        await add_identity(app, other)
        for headers in ({}, {"X-Workspace-ID": str(workspace)}):
            rows = await other.get(PREFIX + "/projects", headers=headers)
            assert rows.status_code in (200, 403)
            if rows.status_code == 200:
                assert rows.json() == []
        for endpoint, payload in (
            ("/projects/" + project["id"], {"name": "越权修改"}),
            ("/conversations/" + conversation_id, {"title": "越权修改"}),
        ):
            response = await other.patch(PREFIX + endpoint, json=payload)
            assert response.status_code == 404
        assert (await other.get(PREFIX + "/conversations", params={"status": "all"})).json()["total"] == 0
        assert (await other.post("/api/conversations", json={"project_id": project["id"]})).status_code == 404


async def test_same_workspace_member_isolation(chat: tuple[FastAPI, AsyncClient, ControlledProvider]) -> None:
    """工作空间管理员也只访问自己的会话，移动到他人项目时事务回滚。"""
    app, owner, _ = chat
    async with app.state.database.session_factory() as session:
        workspace = await session.get(Workspace, app.state.test_scope.workspace_id)
        assert workspace is not None
        slug = workspace.slug
    owner_id = await new_conversation(owner)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as other:
        await add_identity(app, other, workspace=slug, role="admin")
        project = (await other.post(PREFIX + "/projects", json={"name": "其他管理员项目"})).json()
        assert (await owner.get(PREFIX + "/projects")).json() == []
        assert (await other.get(PREFIX + "/conversations")).json()["total"] == 0
        assert (await other.patch(PREFIX + "/conversations/" + owner_id, json={"pinned": True})).status_code == 404
        moved = await owner.patch(PREFIX + "/conversations/" + owner_id, json={
            "title": "不应提交的改名", "project_id": project["id"],
        })
        assert moved.status_code == 404
        rows = (await owner.get(PREFIX + "/conversations")).json()["items"]
        assert len(rows) == 1 and rows[0]["title"].startswith("QA-TEST-") and rows[0]["project_id"] is None
