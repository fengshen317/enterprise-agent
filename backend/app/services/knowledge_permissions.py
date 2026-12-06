"""受控库的角色计算、访问条件和成员组变更。"""

from collections import defaultdict
from typing import cast
from uuid import UUID

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.elements import ColumnElement

from app.core.errors import ApplicationError
from app.models.document_control import DocumentControlRevision
from app.models.identity import User, WorkspaceMembership
from app.models.knowledge import (
    KnowledgeBase,
    KnowledgeDocument,
    KnowledgeGroupMember,
    KnowledgeLibraryGrant,
    KnowledgeMemberGroup,
    KnowledgePermissionAudit,
)
from app.schemas.knowledge import (
    KnowledgeLibraryAction,
    KnowledgeLibraryGrantInput,
    KnowledgeLibraryPermissions,
    KnowledgeLibraryPermissionsView,
    KnowledgeLibraryRole,
    KnowledgePermissionGroupInput,
    KnowledgePermissionGroupView,
    KnowledgePermissionSubjects,
    KnowledgePermissionUser,
)

ROLE_ACTION: dict[KnowledgeLibraryRole, KnowledgeLibraryAction] = {
    "reader": "read",
    "contributor": "contribute",
    "reviewer": "review",
    "publisher": "publish",
    "manager": "manage",
    "history": "history",
}


def grant_subject(
    user_id: UUID | InstrumentedAttribute[UUID],
) -> ColumnElement[bool]:
    """匹配本人的授权或当前工作空间中的有效组关系。"""
    group = (
        select(KnowledgeGroupMember.group_id)
        .where(
            KnowledgeGroupMember.workspace_id == KnowledgeLibraryGrant.workspace_id,
            KnowledgeGroupMember.group_id == KnowledgeLibraryGrant.subject_id,
            KnowledgeGroupMember.user_id == user_id,
        )
        .correlate(KnowledgeLibraryGrant, WorkspaceMembership)
        .exists()
    )
    return or_(
        and_(KnowledgeLibraryGrant.subject_type == "user", KnowledgeLibraryGrant.subject_id == user_id),
        and_(KnowledgeLibraryGrant.subject_type == "group", group),
    )


def library_visible(user_id: UUID | InstrumentedAttribute[UUID]) -> ColumnElement[bool]:
    """为目录、待办、检索和原件使用相同的库访问条件。"""
    grant = (
        select(KnowledgeLibraryGrant.kb_id)
        .where(
            KnowledgeLibraryGrant.kb_id == KnowledgeBase.id,
            KnowledgeLibraryGrant.workspace_id == KnowledgeBase.workspace_id,
            grant_subject(user_id),
        )
        .correlate(KnowledgeBase, WorkspaceMembership)
        .exists()
    )
    return or_(
        KnowledgeBase.owner_user_id == user_id,
        and_(KnowledgeBase.visibility == "workspace", or_(KnowledgeBase.access_scope == "workspace", grant)),
    )


def library_role(user_id: UUID | InstrumentedAttribute[UUID], role: KnowledgeLibraryRole) -> ColumnElement[bool]:
    """供列表和分配候选在单个查询中检查某个显式库角色。"""
    return select(KnowledgeLibraryGrant.kb_id).where(
        KnowledgeLibraryGrant.kb_id == KnowledgeBase.id,
        KnowledgeLibraryGrant.workspace_id == KnowledgeBase.workspace_id,
        KnowledgeLibraryGrant.role == role, grant_subject(user_id),
    ).correlate(KnowledgeBase, WorkspaceMembership).exists()


async def library_actions(
    session: AsyncSession, kb: KnowledgeBase, user_id: UUID, workspace_role: str,
) -> set[KnowledgeLibraryAction]:
    """计算库角色并保留未升级库的现有职责。"""
    legacy_manager = kb.owner_user_id == user_id or (kb.visibility == "workspace" and workspace_role == "admin")
    if not kb.permissions_revision:
        if kb.control_kind and legacy_manager:
            return {"read", "contribute", "review", "publish", "manage", "history"}
        actions: set[KnowledgeLibraryAction] = set()
        if kb.visibility == "workspace" or legacy_manager:
            actions.add("read")
        if legacy_manager:
            actions.add("manage")
        if kb.control_kind and "read" in actions:
            actions.add("review")
        return actions
    assigned = set(await session.scalars(select(KnowledgeLibraryGrant.role).where(
        KnowledgeLibraryGrant.kb_id == kb.id, KnowledgeLibraryGrant.workspace_id == kb.workspace_id,
        grant_subject(user_id),
    )))
    actions = {ROLE_ACTION[cast(KnowledgeLibraryRole, role)] for role in assigned}
    if kb.owner_user_id == user_id:
        actions.add("manage")
    if actions or kb.access_scope == "workspace":
        actions.add("read")
    return actions


def active_people(workspace_id: UUID) -> tuple[ColumnElement[bool], ...]:
    """限定组和授权主体为当前空间有效账号。"""
    return (
        WorkspaceMembership.workspace_id == workspace_id,
        WorkspaceMembership.status == "active",
        User.status == "active",
    )


async def permission_subjects(session: AsyncSession, workspace_id: UUID) -> KnowledgePermissionSubjects:
    """返回有效成员与部门、项目组。"""
    people = await session.execute(select(User.id, User.display_name, WorkspaceMembership.role)
        .join(WorkspaceMembership, WorkspaceMembership.user_id == User.id)
        .where(*active_people(workspace_id)).order_by(User.display_name, User.id))
    users = [
        KnowledgePermissionUser(
            user_id=user_id, display_name=name, workspace_role="admin" if role == "admin" else "member",
        )
        for user_id, name, role in people
    ]
    groups = await session.scalars(select(KnowledgeMemberGroup).where(
        KnowledgeMemberGroup.workspace_id == workspace_id,
    ).order_by(KnowledgeMemberGroup.name, KnowledgeMemberGroup.id))
    members = await session.execute(select(KnowledgeGroupMember.group_id, KnowledgeGroupMember.user_id)
        .where(KnowledgeGroupMember.workspace_id == workspace_id))
    member_map: dict[UUID, list[UUID]] = defaultdict(list)
    active_ids = {item.user_id for item in users}
    for group_id, user_id in members:
        if user_id in active_ids:
            member_map[group_id].append(user_id)
    return KnowledgePermissionSubjects(users=users, groups=[
        KnowledgePermissionGroupView(
            id=group.id, name=group.name, kind="department" if group.kind == "department" else "project",
            member_ids=sorted(member_map[group.id]),
        )
        for group in groups
    ])


async def store_group(
    session: AsyncSession, workspace_id: UUID, actor_id: UUID, body: KnowledgePermissionGroupInput,
    group_id: UUID | None,
) -> KnowledgePermissionGroupView:
    """原子创建或调整成员组，并拒绝跨空间成员。"""
    member_ids = set(body.member_ids)
    active_ids = set(await session.scalars(select(User.id)
        .join(WorkspaceMembership, WorkspaceMembership.user_id == User.id)
        .where(*active_people(workspace_id), User.id.in_(member_ids))))
    if active_ids != member_ids:
        raise ApplicationError("KNOWLEDGE_PERMISSION_MEMBER", "只能选择当前工作空间的有效成员", 422)
    if group_id is None:
        group = KnowledgeMemberGroup(workspace_id=workspace_id, name=body.name, kind=body.kind)
        session.add(group)
    else:
        previous = await session.scalar(select(KnowledgeMemberGroup).where(
            KnowledgeMemberGroup.workspace_id == workspace_id, KnowledgeMemberGroup.id == group_id,
        ).with_for_update())
        if previous is None:
            raise ApplicationError("KNOWLEDGE_GROUP_NOT_FOUND", "成员组不存在", 404)
        group = previous
        if group.kind != body.kind and await session.scalar(select(KnowledgeBase.id)
            .where(KnowledgeBase.control_group_id == group.id).limit(1)):
            raise ApplicationError("KNOWLEDGE_GROUP_IN_USE", "已有知识库关联该组，无法修改组类别", 409)
        group.name = body.name
        group.kind = body.kind
        await session.execute(delete(KnowledgeGroupMember).where(KnowledgeGroupMember.group_id == group.id))
    try:
        await session.flush()
    except IntegrityError as exc:
        if "uq_knowledge_member_groups_name" not in str(exc.orig):
            raise
        raise ApplicationError("KNOWLEDGE_GROUP_DUPLICATE", "同类成员组已使用该名称", 409) from exc
    session.add_all([
        KnowledgeGroupMember(group_id=group.id, workspace_id=workspace_id, user_id=user_id)
        for user_id in member_ids
    ])
    view = KnowledgePermissionGroupView(id=group.id, name=body.name, kind=body.kind, member_ids=sorted(member_ids))
    session.add(KnowledgePermissionAudit(
        workspace_id=workspace_id, actor_id=actor_id, target_id=group.id,
        action="group_updated" if group_id else "group_created", details=view.model_dump(mode="json"),
    ))
    return view


async def permission_view(session: AsyncSession, kb: KnowledgeBase) -> KnowledgeLibraryPermissionsView:
    """向库管理者返回当前授权及权限选择器数据。"""
    entries = await session.scalars(select(KnowledgeLibraryGrant).where(KnowledgeLibraryGrant.kb_id == kb.id)
        .order_by(KnowledgeLibraryGrant.subject_type, KnowledgeLibraryGrant.subject_id, KnowledgeLibraryGrant.role))
    roles: dict[tuple[str, UUID], list[KnowledgeLibraryRole]] = defaultdict(list)
    for entry in entries:
        roles[(entry.subject_type, entry.subject_id)].append(cast(KnowledgeLibraryRole, entry.role))
    subjects = await permission_subjects(session, kb.workspace_id)
    if kb.permissions_revision == 0:
        # 第一次配置时给出可编辑的旧职责映射，避免直接保存丢失在办审批。
        pending = set(await session.scalars(
            select(DocumentControlRevision.reviewer_id)
            .join(KnowledgeDocument, KnowledgeDocument.id == DocumentControlRevision.document_id)
            .where(KnowledgeDocument.kb_id == kb.id, DocumentControlRevision.status == "review")
        ))
        for user in subjects.users:
            if user.user_id == kb.owner_user_id or user.workspace_role == "admin":
                roles[("user", user.user_id)] = ["contributor", "reviewer", "publisher", "manager", "history"]
            elif user.user_id in pending:
                roles[("user", user.user_id)] = ["reviewer"]
    return KnowledgeLibraryPermissionsView(
        revision=kb.permissions_revision, owner_user_id=kb.owner_user_id,
        visibility="restricted" if kb.access_scope == "restricted" else "workspace",
        online_editing_enabled=kb.online_editing_enabled,
        grants=[
            KnowledgeLibraryGrantInput(
                subject_type="user" if subject_type == "user" else "group", subject_id=subject_id, roles=granted,
            ) for (subject_type, subject_id), granted in roles.items()
        ],
        users=subjects.users, groups=subjects.groups,
    )


async def store_library_permissions(
    session: AsyncSession, kb: KnowledgeBase, actor_id: UUID, body: KnowledgeLibraryPermissions,
) -> None:
    """在库锁保护下保存完整策略，防止丢失并行修改。"""
    if not kb.control_kind:
        raise ApplicationError("DOCUMENT_CONTROL_REQUIRED", "仅受控库支持库角色配置", 409)
    if kb.permissions_revision != body.revision:
        raise ApplicationError("KNOWLEDGE_PERMISSION_CONFLICT", "库权限已更新，请刷新后重试", 409)
    subjects = await permission_subjects(session, kb.workspace_id)
    valid_ids = {"user": {item.user_id for item in subjects.users}, "group": {item.id for item in subjects.groups}}
    grants = {(grant.subject_type, grant.subject_id, role) for grant in body.grants for role in grant.roles}
    if any(subject_id not in valid_ids[kind] for kind, subject_id, _ in grants):
        raise ApplicationError("KNOWLEDGE_PERMISSION_MEMBER", "授权包含其他空间或已停用的成员", 422)
    await session.execute(delete(KnowledgeLibraryGrant).where(KnowledgeLibraryGrant.kb_id == kb.id))
    session.add_all([
        KnowledgeLibraryGrant(kb_id=kb.id, workspace_id=kb.workspace_id, subject_type=kind, subject_id=user, role=role)
        for kind, user, role in grants
    ])
    kb.access_scope = body.visibility
    kb.permissions_revision += 1
    session.add(KnowledgePermissionAudit(
        workspace_id=kb.workspace_id, actor_id=actor_id, target_id=kb.id, action="policy_updated",
        details={**body.model_dump(mode="json"), "revision": kb.permissions_revision},
    ))
