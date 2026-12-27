"""工作台的私有记忆管理接口。"""

from uuid import UUID

from fastapi import APIRouter, Query, Response

from app.api.auth import ScopeDependency
from app.api.chat import RuntimeDependency
from app.schemas.chat_memory import MemoryCreate, MemoryLibrary, MemorySettings, MemoryUpdate, MemoryView
from app.services import chat_memory

router = APIRouter(prefix="/api/chat/memories", tags=["问答记忆"])


@router.get("")
async def memories(
    scope: ScopeDependency, runtime: RuntimeDependency, response: Response,
    project_id: UUID | None = None, conversation_id: UUID | None = None,
) -> MemoryLibrary:
    """列出当前账号的个人记忆及本项目记忆，禁止共享缓存。"""
    response.headers["Cache-Control"] = "private, no-store"
    async with runtime.store.factory() as session:
        return await chat_memory.library(session, scope, project_id, conversation_id)


@router.put("/settings")
async def settings(body: MemorySettings, scope: ScopeDependency, runtime: RuntimeDependency) -> MemorySettings:
    """仅调整本人在这个工作空间的开关。"""
    async with runtime.store.factory.begin() as session:
        await chat_memory.set_enabled(session, scope, body.enabled)
    return body


@router.post("", status_code=201)
async def create(body: MemoryCreate, scope: ScopeDependency, runtime: RuntimeDependency) -> MemoryView:
    """保存经确认的个人或项目记忆。"""
    async with runtime.store.factory.begin() as session:
        return await chat_memory.create(session, scope, body)


@router.patch("/{entry_id}")
async def edit(
    entry_id: UUID, body: MemoryUpdate, scope: ScopeDependency, runtime: RuntimeDependency,
) -> MemoryView:
    """修改指定版本的正文或启用状态。"""
    async with runtime.store.factory.begin() as session:
        return await chat_memory.edit(session, scope, entry_id, body)


@router.delete("/{entry_id}", status_code=204)
async def forget(
    entry_id: UUID, scope: ScopeDependency, runtime: RuntimeDependency, version: int = Query(ge=1),
) -> None:
    """彻底移除一条记忆，历史问答仍保留。"""
    async with runtime.store.factory.begin() as session:
        await chat_memory.forget(session, scope, entry_id, version)
