"""私有项目与历史会话管理，复用问答接口的身份范围。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import ScopeDependency
from app.api.chat import RuntimeDependency
from app.core.errors import ApplicationError
from app.models.conversation import Conversation, ConversationOrganization, ConversationProject, Message
from app.schemas.auth import ResourceScope
from app.services.auth import owned_conversations, require_membership

router = APIRouter(prefix="/api/conversation-library", tags=["对话管理"])


class ProjectInput(BaseModel):
    """项目名称和说明。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=1000)


class ProjectView(ProjectInput):
    """已保存的项目。"""

    model_config = ConfigDict(from_attributes=True)
    id: UUID


class ConversationUpdate(BaseModel):
    """仅修改明确提交的字段，允许移回未归类。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    title: str | None = Field(default=None, min_length=1, max_length=200)
    status: Literal["active", "archived"] | None = None
    project_id: UUID | None = None
    pinned: bool | None = None


class LibraryItem(BaseModel):
    """会话列表公开字段。"""

    id: UUID
    title: str
    status: str
    updated_at: datetime
    project_id: UUID | None
    pinned: bool


class LibraryPage(BaseModel):
    """服务端分页结果。"""

    items: list[LibraryItem]
    total: int


async def owned_project(session: AsyncSession, scope: ResourceScope, project_id: UUID) -> ConversationProject:
    """确认目标项目属于当前成员，防止跨账号移动会话。"""
    project = await session.scalar(select(ConversationProject).where(
        ConversationProject.id == project_id,
        ConversationProject.workspace_id == scope.workspace_id,
        ConversationProject.user_id == scope.user_id,
    ))
    if project is None:
        raise ApplicationError("PROJECT_NOT_FOUND", "项目不存在或无权访问", 404)
    return project


@router.get("/projects", response_model=list[ProjectView])
async def projects(scope: ScopeDependency, runtime: RuntimeDependency) -> list[ProjectView]:
    """列出当前账号在本工作空间的项目。"""
    async with runtime.store.factory() as session:
        await require_membership(session, scope)
        rows = await session.scalars(select(ConversationProject).where(
            ConversationProject.workspace_id == scope.workspace_id,
            ConversationProject.user_id == scope.user_id,
        ).order_by(ConversationProject.name, ConversationProject.id))
        return [ProjectView.model_validate(row) for row in rows]


@router.post("/projects", response_model=ProjectView, status_code=201)
async def create_project(body: ProjectInput, scope: ScopeDependency, runtime: RuntimeDependency) -> ProjectView:
    """新建个人项目。"""
    async with runtime.store.factory.begin() as session:
        await require_membership(session, scope, write=True)
        project = ConversationProject(workspace_id=scope.workspace_id, user_id=scope.user_id, **body.model_dump())
        session.add(project)
        await session.flush()
        return ProjectView.model_validate(project)


@router.patch("/projects/{project_id}", response_model=ProjectView)
async def edit_project(
    project_id: UUID, body: ProjectInput, scope: ScopeDependency, runtime: RuntimeDependency,
) -> ProjectView:
    """编辑项目名称和说明。"""
    async with runtime.store.factory.begin() as session:
        await require_membership(session, scope, write=True)
        project = await owned_project(session, scope, project_id)
        project.name = body.name
        project.description = body.description
        return ProjectView.model_validate(project)


@router.get("/conversations", response_model=LibraryPage)
async def conversations(
    scope: ScopeDependency, runtime: RuntimeDependency,
    query: str = Query(default="", max_length=200),
    project_id: UUID | None = None, unfiled: bool = False,
    status: Literal["active", "archived", "all"] = "active", pinned: bool = False,
    offset: int = Query(default=0, ge=0), limit: int = Query(default=20, ge=1, le=50),
) -> LibraryPage:
    """按标题、正文、项目和状态搜索，先鉴权过滤再分页。"""
    async with runtime.store.factory() as session:
        await require_membership(session, scope)
        statement = owned_conversations(scope).outerjoin(
            ConversationOrganization, ConversationOrganization.conversation_id == Conversation.id,
        )
        if status != "all":
            statement = statement.where(Conversation.status == status)
        if project_id is not None:
            await owned_project(session, scope, project_id)
            statement = statement.where(ConversationOrganization.project_id == project_id)
        if unfiled:
            statement = statement.where(ConversationOrganization.project_id.is_(None))
        if pinned:
            statement = statement.where(ConversationOrganization.pinned.is_(True))
        if query.strip():
            term = query.strip()
            message_match = select(Message.id).where(
                Message.conversation_id == Conversation.id,
                Message.content.icontains(term, autoescape=True),
            ).exists()
            project_match = select(ConversationProject.id).where(
                ConversationProject.id == ConversationOrganization.project_id,
                ConversationProject.name.icontains(term, autoescape=True),
            ).exists()
            statement = statement.where(or_(
                Conversation.title.icontains(term, autoescape=True), message_match, project_match,
            ))
        total = await session.scalar(select(func.count()).select_from(statement.subquery()))
        rows = (await session.execute(statement.add_columns(
            ConversationOrganization.project_id, ConversationOrganization.pinned,
        ).order_by(Conversation.updated_at.desc(), Conversation.id.desc()).offset(offset).limit(limit))).all()
        return LibraryPage(total=total or 0, items=[
            LibraryItem(id=row.id, title=row.title, status=row.status, updated_at=row.updated_at,
                        project_id=project, pinned=bool(pin))
            for row, project, pin in rows
        ])


@router.patch("/conversations/{conversation_id}", response_model=LibraryItem)
async def update_conversation(
    conversation_id: UUID, body: ConversationUpdate, scope: ScopeDependency, runtime: RuntimeDependency,
) -> LibraryItem:
    """事务内锁定会话并修改归类，避免并发更新丢失。"""
    async with runtime.store.factory.begin() as session:
        await require_membership(session, scope, write=True)
        conversation = await session.scalar(
            owned_conversations(scope).where(Conversation.id == conversation_id).with_for_update(),
        )
        if conversation is None:
            raise ApplicationError("CONVERSATION_NOT_FOUND", "对话不存在或无权访问", 404)
        organization = await session.get(ConversationOrganization, conversation_id)
        if organization is None:
            organization = ConversationOrganization(conversation_id=conversation_id, pinned=False)
            session.add(organization)
        if "project_id" in body.model_fields_set:
            if body.project_id is not None:
                await owned_project(session, scope, body.project_id)
            organization.project_id = body.project_id
        if body.pinned is not None:
            organization.pinned = body.pinned
        if body.title is not None:
            conversation.title = body.title
        if body.status is not None:
            conversation.status = body.status
        return LibraryItem(id=conversation.id, title=conversation.title, status=conversation.status,
                           updated_at=conversation.updated_at, project_id=organization.project_id,
                           pinned=organization.pinned)
