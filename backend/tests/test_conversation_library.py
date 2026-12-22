"""隔离 SQLite 验证会话归类事务与所有者查询，不调用外部模型。"""

from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import conversation_library as library
from app.core.errors import ApplicationError
from app.models.conversation import Conversation, ConversationOrganization, ConversationProject
from app.schemas.auth import ResourceScope
from app.services import chat_store


@pytest.fixture
async def storage(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Any]:
    """提供真实 SQL 事务，成员身份校验由固定作用域代替。"""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        for table in (ConversationProject.__table__, Conversation.__table__, ConversationOrganization.__table__):
            await connection.run_sync(lambda sync, table=table: table.create(sync))
        await connection.execute(text("CREATE TABLE messages (id UUID, conversation_id UUID, content TEXT)"))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(library, "require_membership", AsyncMock())
    monkeypatch.setattr(chat_store, "require_membership", AsyncMock())
    runtime = SimpleNamespace(store=chat_store.ChatStore(factory))
    scope = ResourceScope(uuid4(), uuid4())
    async with factory.begin() as session:
        conversation = Conversation(title="旧会话", workspace_id=scope.workspace_id, created_by_user_id=scope.user_id)
        session.add(conversation)
        await session.flush()
        conversation_id = conversation.id
    yield runtime, scope, conversation_id
    await engine.dispose()


async def test_organize_archive_and_restore(storage: Any) -> None:
    """旧会话可以迁移、重命名、置顶并归档恢复。"""
    runtime, scope, conversation_id = storage
    project = await library.create_project(library.ProjectInput(name="知识项目"), scope, runtime)
    changed = await library.update_conversation(
        conversation_id, library.ConversationUpdate(project_id=project.id, pinned=True, title="新名称"), scope, runtime,
    )
    assert changed.project_id == project.id and changed.pinned and changed.title == "新名称"
    await library.update_conversation(
        conversation_id, library.ConversationUpdate(status="archived"), scope, runtime,
    )
    page = await library.conversations(scope, runtime, "", project.id, False, "archived", True, 0, 20)
    assert page.total == 1 and page.items[0].id == conversation_id
    await library.update_conversation(
        conversation_id, library.ConversationUpdate(status="active", project_id=None), scope, runtime,
    )
    page = await library.conversations(scope, runtime, "", None, True, "active", False, 0, 20)
    assert page.total == 1 and page.items[0].project_id is None


async def test_owner_isolation_and_search(storage: Any) -> None:
    """其他账号无法搜索或修改会话，也不能将会话移入他人项目。"""
    runtime, scope, conversation_id = storage
    other = ResourceScope(uuid4(), scope.workspace_id)
    project = await library.create_project(library.ProjectInput(name="私有项目"), other, runtime)
    with pytest.raises(ApplicationError, match="项目不存在"):
        await library.update_conversation(
            conversation_id, library.ConversationUpdate(project_id=project.id), scope, runtime,
        )
    with pytest.raises(ApplicationError, match="对话不存在"):
        await library.update_conversation(
            conversation_id, library.ConversationUpdate(title="越权"), other, runtime,
        )
    page = await library.conversations(other, runtime, "旧会话", None, False, "all", False, 0, 20)
    assert page.total == 0
    page = await library.conversations(scope, runtime, "旧会话", None, False, "all", False, 0, 1)
    assert page.total == 1 and len(page.items) == 1
    async with runtime.store.factory.begin() as session:
        await session.execute(
            text("INSERT INTO messages (id, conversation_id, content) VALUES (:id, :conversation, :content)"),
            {"id": uuid4().hex, "conversation": conversation_id.hex, "content": "跨页表格的正文证据"},
        )
    page = await library.conversations(scope, runtime, "正文证据", None, False, "all", False, 0, 20)
    assert page.total == 1


async def test_creation_assigns_project_atomically(storage: Any) -> None:
    """项目归属与会话一起提交，错误项目不遗留新对话。"""
    runtime, scope, _ = storage
    project = await library.create_project(library.ProjectInput(name="创建归属"), scope, runtime)
    created = await runtime.store.create_conversation("项目问答", scope, project_id=project.id)
    page = await library.conversations(scope, runtime, "", project.id, False, "active", False, 0, 20)
    assert page.total == 1 and page.items[0].id == created.id
    with pytest.raises(ApplicationError, match="项目不存在"):
        await runtime.store.create_conversation("不应保存", scope, project_id=uuid4())
    page = await library.conversations(scope, runtime, "不应保存", None, False, "all", False, 0, 20)
    assert page.total == 0
