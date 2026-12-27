"""从当前用户、智能体和工作空间权限推导问答可显式使用的能力。"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.capabilities.spec import AgentAssembly, SkillSnapshot
from app.connectors.catalog import PERSONAL_CONNECTORS
from app.core.config import Settings
from app.core.errors import ApplicationError
from app.models.connector import Connector
from app.models.skill import Skill, SkillVersion
from app.schemas.auth import ResourceScope
from app.schemas.chat import ComposerOption, ComposerOptions, ComposerSelection


@dataclass
class ComposerResources:
    """选项和运行装配共享同一份授权结果。"""

    skills: dict[UUID, SkillSnapshot]
    connectors: dict[str, str]

    def options(self, capacity: int, *, knowledge_available: bool) -> ComposerOptions:
        """只向页面公开标识和展示名称。

        Args:
            capacity: 上下文的业务字符预算。
            knowledge_available: 问答运行时是否装配了知识库服务，具体库的可见范围另行鉴权。

        Returns:
            可用选项列表。
        """
        return ComposerOptions(
            skills=[ComposerOption(key=str(item.id), name=item.name) for item in self.skills.values()],
            connectors=[ComposerOption(key=key, name=name) for key, name in self.connectors.items()],
            capacity=capacity,
            knowledge_available=knowledge_available,
        )

    def apply(self, assembly: AgentAssembly, selection: ComposerSelection, settings: Settings) -> dict[str, object]:
        """固定显式技能版本和连接器偏好，保留原有审批和工具权限。

        Args:
            assembly: 当前智能体可运行的能力。
            selection: 用户本轮选择。
            settings: 执行时的技能预算。

        Returns:
            可持久化的运行能力快照。
        """
        if set(selection.skills) - self.skills.keys() or set(selection.connectors) - self.connectors.keys():
            raise ApplicationError("COMPOSER_RESOURCE_UNAVAILABLE", "所选能力已不可用，请重新选择", 409)
        skills = {item.id: item for item in assembly.skills}
        skills.update({key: self.skills[key] for key in selection.skills})
        always = [s for s in skills.values() if s.activation == "always" or s.id in selection.skills]
        if (len(always) > settings.skill_always_on_max
                or sum(len(item.content) for item in always) > settings.skill_context_characters):
            raise ApplicationError("SKILL_BUDGET_EXCEEDED", "所选技能超过本轮预算，请减少技能数量", 422)
        snapshot = dict(assembly.snapshot)
        snapshot["skills"] = [
            {"id": str(s.id), "key": s.key, "version": s.version, "sha256": s.sha256,
             "activation": "always" if s.id in selection.skills else s.activation} for s in skills.values()
        ]
        snapshot["selection_labels"] = ([self.skills[key].name for key in selection.skills]
                                        + [self.connectors[key] for key in selection.connectors])
        snapshot["selection"] = selection.model_dump(mode="json", exclude_defaults=True)
        return snapshot


async def available_resources(
    session: AsyncSession, scope: ResourceScope, assembly: AgentAssembly, settings: Settings,
) -> ComposerResources:
    """按权限和工具依赖生成本轮可选择的能力。

    Args:
        session: 当前数据库会话。
        scope: 已验证的成员和空间。
        assembly: 当前智能体实际装配的工具与技能。
        settings: 部署级工具开关。

    Returns:
        可在本轮激活的已发布技能与已授权连接器。
    """
    if not settings.tools_enabled:
        return ComposerResources({}, {})
    tool_keys = {item.key for item in assembly.tools}
    connector_keys = {item.connector_key for item in assembly.tools if item.connector_key}
    unhealthy = ("not_configured", "permission_denied", "command_failed", "invalid_output", "timeout", "check_failed")
    shared_ready = (
        (Connector.status == "connected") & Connector.last_checked_at.is_not(None)
        & Connector.auth_status.in_(("authorized", "not_required"))
        & or_(Connector.last_error_code.is_(None), Connector.last_error_code.not_in(unhealthy))
    )
    connector_query = select(Connector.key, Connector.name).where(
        Connector.key.in_(connector_keys), Connector.enabled.is_(True),
        or_(Connector.key.in_(PERSONAL_CONNECTORS), shared_ready),
    ).order_by(Connector.name)
    connectors = dict((await session.execute(connector_query)).tuples().all())
    bound = {item.id: item for item in assembly.skills}
    query = select(Skill, SkillVersion).join(SkillVersion, SkillVersion.skill_id == Skill.id).where(
        Skill.workspace_id == scope.workspace_id, Skill.status != "archived", SkillVersion.published_at.is_not(None),
        or_(Skill.visibility == "workspace", Skill.owner_user_id == scope.user_id),
    )
    if assembly.agent_id is None:
        query = query.where(Skill.status == "published", SkillVersion.version == Skill.current_version)
    else:
        query = query.where(Skill.id.in_(bound))
    skills: dict[UUID, SkillSnapshot] = {}
    for skill, version in (await session.execute(query.order_by(Skill.name))).tuples():
        if assembly.agent_id is not None and bound[skill.id].version != version.version:
            continue
        if set(version.tool_keys) <= tool_keys:
            skills[skill.id] = SkillSnapshot(
                skill.id, skill.key, skill.name, version.version, version.content_md, "always",
                tuple(version.tool_keys), version.knowledge_scope, version.content_sha256,
            )
    return ComposerResources(skills, connectors)
