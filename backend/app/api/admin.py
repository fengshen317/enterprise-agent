"""当前工作空间管理员接口，沿用 Cookie、Origin 和 CSRF 校验。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.api.auth import ScopeDependency, SystemAdminDependency
from app.api.provider_credentials import provider_key
from app.capabilities.registry import ToolRegistry
from app.core.errors import ApplicationError
from app.schemas.admin import AdminAuditView, MemberCreate, MemberPage, MemberUpdate, MemberView
from app.schemas.auth import ResourceScope
from app.schemas.model_profiles import ModelAvailability, ModelProfileDraft, ModelProfileEdit, ModelProfileView
from app.services.admin import AdminService
from app.services.config_probe import ConfigCheck, probe_connections
from app.services.config_service import ConfigGroup, ConfigItem, ConfigService
from app.services.model_catalog import (
    ModelCatalogRequest,
    ModelProviderPreset,
    discover_model_ids,
    list_model_providers,
)
from app.services.model_discovery import (
    CapabilityChange,
    CapabilityOptions,
    CatalogConnection,
    CatalogItem,
    MediaDraft,
    MediaView,
    discover,
)
from app.services.provider_health import ProviderHealth, Report

router = APIRouter(prefix="/api/admin", tags=["空间成员管理"])


def service(request: Request) -> AdminService:
    """获取管理服务。

    Args:
        request: 当前应用请求。

    Returns:
        使用应用会话工厂的服务。
    """
    return AdminService(request.app.state.database.session_factory, request.app.state.settings)


@router.get("/members", response_model=MemberPage)
async def members(
    request: Request,
    response: Response,
    scope: ScopeDependency,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    q: Annotated[str, Query(max_length=100)] = "",
    active_only: bool = False,
) -> MemberPage:
    """分页列出当前空间成员。

    Args:
        request: 应用请求。
        response: 禁止缓存管理资料。
        scope: 可信身份。
        offset: 分页偏移。
        limit: 页大小。
        q: 搜索词。
        active_only: 仅统计账号和空间访问均已启用的成员。

    Returns:
        当前空间成员列表。
    """
    response.headers["Cache-Control"] = "no-store"
    return await service(request).members(scope, offset, limit, q, active_only=active_only)


@router.post("/members", response_model=MemberView, status_code=201)
async def create_member(body: MemberCreate, request: Request, scope: ScopeDependency) -> MemberView:
    """创建新账号并加入当前空间。

    Args:
        body: 新账号与角色。
        request: 应用请求。
        scope: 可信身份。

    Returns:
        新成员，不包含口令或哈希。
    """
    return await service(request).create(scope, body)


@router.post("/members/{user_id}", response_model=MemberView)
async def update_member(user_id: UUID, body: MemberUpdate, request: Request, scope: ScopeDependency) -> MemberView:
    """更新当前空间成员角色与状态。

    Args:
        user_id: 目标成员。
        body: 角色与状态。
        request: 应用请求。
        scope: 可信身份。

    Returns:
        更新后的成员。
    """
    return await service(request).update(scope, user_id, body)


@router.post("/members/{user_id}/reset-password", status_code=204)
async def reset_member_password(user_id: UUID, request: Request, scope: ScopeDependency) -> Response:
    """授权后将目标成员重置为部署的统一初始密码。"""
    await service(request).reset_password(scope, user_id)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/audits", response_model=list[AdminAuditView])
async def audits(
    request: Request,
    response: Response,
    scope: ScopeDependency,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[AdminAuditView]:
    """分页读取当前空间的管理操作记录。

    Args:
        request: 应用请求。
        response: 禁止缓存审计资料。
        scope: 可信身份。
        offset: 分页偏移。
        limit: 页大小。

    Returns:
        安全操作快照。
    """
    response.headers["Cache-Control"] = "no-store"
    return await service(request).audits(scope, offset, limit)


@router.get("/configs", response_model=list[ConfigItem])
async def list_configs(request: Request, response: Response, identity: SystemAdminDependency) -> list[ConfigItem]:
    """列出可管理的集成配置项（密钥掩码）。

    Args:
        request: 当前请求。
        response: 禁止缓存配置。
        identity: 通过部署级鉴权的可信身份。

    Returns:
        配置项列表。
    """
    response.headers["Cache-Control"] = "no-store"
    config_service: ConfigService = request.app.state.config_service
    return await config_service.list_configs()


async def _require_admin(request: Request, scope: ResourceScope) -> None:
    """复核当前用户是空间管理员。"""
    from sqlalchemy import select

    from app.models.identity import WorkspaceMembership

    async with request.app.state.database.session_factory() as session:
        role = await session.scalar(
            select(WorkspaceMembership.role).where(
                WorkspaceMembership.workspace_id == scope.workspace_id,
                WorkspaceMembership.user_id == scope.user_id,
                WorkspaceMembership.status == "active",
            )
        )
    if role != "admin":
        raise ApplicationError("ADMIN_REQUIRED", "只有空间管理员可以管理配置", 403)


class ConfigUpdateItem(BaseModel):
    """单个配置项更新。"""

    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=64)
    value: str = Field(min_length=0, max_length=10000)


class ConfigUpdateRequest(BaseModel):
    """批量更新配置。"""

    model_config = ConfigDict(extra="forbid")
    configs: list[ConfigUpdateItem] = Field(min_length=1, max_length=20)


class ConfigTestRequest(BaseModel):
    """配置分组与当前表单的临时覆盖值。"""

    model_config = ConfigDict(extra="forbid")
    group: ConfigGroup
    configs: list[ConfigUpdateItem] = Field(default_factory=list, max_length=20)


def _config_values(items: list[ConfigUpdateItem]) -> dict[str, str]:
    """拒绝重复键，避免一条测试请求包含相互矛盾的输入。"""
    values = {item.key: item.value for item in items}
    if len(values) != len(items):
        raise ApplicationError("CONFIG_KEY_DUPLICATE", "同一配置项只能提交一次", 422)
    return values


@router.post("/configs/test", response_model=list[ConfigCheck])
async def test_configs(
    body: ConfigTestRequest, request: Request, response: Response, identity: SystemAdminDependency
) -> list[ConfigCheck]:
    """以系统管理员权限测试当前表单值并返回脱敏的逐项结果。"""
    response.headers["Cache-Control"] = "no-store"
    config_service: ConfigService = request.app.state.config_service
    candidate = await config_service.settings_for_test(body.group, _config_values(body.configs))
    return await probe_connections(candidate, body.group)


@router.get("/model-providers", response_model=list[ModelProviderPreset])
async def model_providers(response: Response, identity: SystemAdminDependency) -> list[ModelProviderPreset]:
    """列出系统管理员可以选择的模型供应商。"""
    response.headers["Cache-Control"] = "no-store"
    return list_model_providers()


@router.post("/model-providers/{provider_id}/models", response_model=list[str])
async def discover_models(
    provider_id: str, body: ModelCatalogRequest, response: Response, identity: SystemAdminDependency
) -> list[str]:
    """仅向选中厂商查询模型，查询凭据不写入数据库。"""
    response.headers["Cache-Control"] = "no-store"
    return await discover_model_ids(provider_id, body.api_key)


@router.post("/model-catalog")
async def inspect_catalog(
    body: CatalogConnection, request: Request, response: Response, identity: SystemAdminDependency,
    credential_ref: str | None = None,
) -> list[CatalogItem]:
    """查询管理员指定的模型服务。"""
    response.headers["Cache-Control"] = "no-store"
    if credential_ref:
        body.api_key = await provider_key(request, credential_ref, body.url, body.api_key)
    health: ProviderHealth | None = getattr(request.app.state, "provider_health", None)
    try:
        items = await discover(body)
    except ApplicationError as exc:
        if health and credential_ref:
            health.record(credential_ref, body.url, body.api_key, 0, exc)
        raise
    if health and credential_ref:
        health.record(credential_ref, body.url, body.api_key, len(items))
    return items


@router.get("/provider-key/health")
async def provider_health_snapshot(
    request: Request, response: Response, identity: SystemAdminDependency,
) -> dict[str, Report]:
    """仅管理员可读最近的企业连接巡检结果。"""
    response.headers["Cache-Control"] = "no-store"
    health: ProviderHealth = request.app.state.provider_health
    return health.snapshot()


@router.post("/provider-key/health")
async def check_provider_health(
    body: CatalogConnection, request: Request, response: Response, identity: SystemAdminDependency, credential_ref: str,
) -> Report:
    """用已保存的同址企业凭据检测目录，不触发推理和配置变更。"""
    response.headers["Cache-Control"] = "no-store"
    secret = await provider_key(request, credential_ref, body.url, body.api_key)
    health: ProviderHealth = request.app.state.provider_health
    return await health.check(body.url, secret, source=credential_ref, age=0)


@router.post("/provider-key/preview")
async def preview_provider_key(
    body: CatalogConnection, request: Request, response: Response, identity: SystemAdminDependency,
    credential_ref: str,
) -> dict[str, str]:
    """仅允许管理员核对同址凭据，短密钥不显示任何字符。"""
    response.headers["Cache-Control"] = "no-store"
    secret = (await provider_key(request, credential_ref, body.url, body.api_key)).get_secret_value()
    mask = "••••••••"
    return {"masked": f"{secret[:4]}{mask}{secret[-4:]}" if len(secret) >= 16 else mask}


@router.put("/provider-key")
async def rotate_provider_key(
    body: CatalogConnection, request: Request, response: Response, identity: SystemAdminDependency,
    create: bool = False,
) -> dict[str, int]:
    """目录验证成功后再替换企业连接，失败保留原凭据。"""
    response.headers["Cache-Control"] = "no-store"
    items = await discover(body) if body.api_key.get_secret_value() else []
    if not items:
        raise ApplicationError("INVALID_PROVIDER", "请提供可读取模型目录的新密钥", 422)
    config: ConfigService = request.app.state.config_service
    updated = await config.rotate_provider_key(
        request.app.state.embedding_profiles, body.url, body.api_key, identity.user_id, create=create,
    )
    health: ProviderHealth | None = getattr(request.app.state, "provider_health", None)
    if health:
        health.record(config.provider_id(body.url), body.url, body.api_key, len(items))
    return {"updated": updated}


@router.get("/model-capabilities")
async def model_capabilities(
    request: Request, response: Response, identity: SystemAdminDependency,
) -> CapabilityOptions:
    """获取企业级任务选择。"""
    response.headers["Cache-Control"] = "no-store"
    config: ConfigService = request.app.state.config_service
    return await config.capabilities(admin=True)


@router.put("/model-capabilities")
async def update_capability(
    body: CapabilityChange, request: Request, response: Response, identity: SystemAdminDependency,
) -> CapabilityOptions:
    """更新一个用途，保留其他默认值。"""
    response.headers["Cache-Control"] = "no-store"
    config: ConfigService = request.app.state.config_service
    await config.change_capability(body, identity.user_id)
    return await config.capabilities(admin=True)


@router.get("/media-models")
async def media_models(request: Request, response: Response, identity: SystemAdminDependency) -> list[MediaView]:
    """列出独立的媒体档案。"""
    response.headers["Cache-Control"] = "no-store"
    config: ConfigService = request.app.state.config_service
    return await config.media_models()


@router.put("/media-models")
async def save_media_model(
    body: MediaDraft, request: Request, response: Response, identity: SystemAdminDependency,
    credential_ref: str | None = None,
) -> MediaView:
    """保存非问答用途的媒体服务连接。"""
    response.headers["Cache-Control"] = "no-store"
    config: ConfigService = request.app.state.config_service
    if credential_ref:
        body.api_key = await provider_key(request, credential_ref, body.url, body.api_key)
    return await config.save_media(body, identity.user_id)


@router.get("/model-profiles", response_model=list[ModelProfileView])
async def list_model_profiles(
    request: Request, response: Response, identity: SystemAdminDependency
) -> list[ModelProfileView]:
    """列出保存的模型，返回配置状态而非明文凭据。"""
    response.headers["Cache-Control"] = "no-store"
    config_service: ConfigService = request.app.state.config_service
    return await config_service.list_model_profiles()


@router.post("/model-profiles", response_model=ModelProfileView, status_code=201)
async def add_model_profile(
    body: ModelProfileDraft, request: Request, response: Response, identity: SystemAdminDependency,
    credential_ref: str | None = None,
) -> ModelProfileView:
    """保存独立模型，默认选择由管理员另行操作。"""
    response.headers["Cache-Control"] = "no-store"
    config_service: ConfigService = request.app.state.config_service
    if credential_ref:
        body.api_key = await provider_key(request, credential_ref, body.base_url, body.api_key)
    return await config_service.add_model_profile(body, identity.user_id)


@router.post("/model-profiles/test", response_model=list[ConfigCheck])
async def test_model_profile(
    body: ModelProfileDraft, request: Request, response: Response, identity: SystemAdminDependency
) -> list[ConfigCheck]:
    """使用所填供应商和独立密钥验证模型，再由管理员自行保存。"""
    response.headers["Cache-Control"] = "no-store"
    config_service: ConfigService = request.app.state.config_service
    candidate = await config_service.settings_for_test("llm", body.config_values())
    return await probe_connections(candidate, "llm")


@router.put("/model-profiles/{profile_id}", response_model=ModelProfileView)
async def edit_model_profile(
    profile_id: UUID, body: ModelProfileEdit, request: Request, response: Response, identity: SystemAdminDependency,
) -> ModelProfileView:
    """更新企业模型档案，已设为默认的档案即时生效。"""
    response.headers["Cache-Control"] = "no-store"
    config: ConfigService = request.app.state.config_service
    return await config.edit_model_profile(profile_id, identity.user_id, body)


@router.post("/model-profiles/{profile_id}/test", response_model=list[ConfigCheck])
async def test_model_profile_edit(
    profile_id: UUID, body: ModelProfileEdit, request: Request, response: Response, identity: SystemAdminDependency,
) -> list[ConfigCheck]:
    """测试企业档案编辑后的配置，兼容留空沿用凭据。"""
    response.headers["Cache-Control"] = "no-store"
    config: ConfigService = request.app.state.config_service
    draft = await config.model_edit_preview(profile_id, identity.user_id, body)
    return await probe_connections(await config.settings_for_test("llm", draft.config_values()), "llm")


@router.patch("/model-profiles/{profile_id}/availability", response_model=ModelAvailability)
async def set_model_availability(
    profile_id: UUID, body: ModelAvailability, request: Request, response: Response,
    identity: SystemAdminDependency,
) -> ModelAvailability:
    """独立控制成员能否选用该企业模型。"""
    response.headers["Cache-Control"] = "no-store"
    config: ConfigService = request.app.state.config_service
    await config.set_model_availability(profile_id, body.available_to_members, identity.user_id)
    return body


@router.post("/model-profiles/{profile_id}/activate", response_model=list[ConfigItem])
async def activate_model_profile(
    profile_id: UUID, request: Request, response: Response, identity: SystemAdminDependency
) -> list[ConfigItem]:
    """切换默认模型并返回工作台生效配置，供前端同步表单。"""
    response.headers["Cache-Control"] = "no-store"
    config_service: ConfigService = request.app.state.config_service
    await config_service.activate_model_profile(profile_id, identity.user_id)
    return await config_service.list_configs()


@router.post("/configs", response_model=list[ConfigItem])
async def update_configs(
    body: ConfigUpdateRequest, request: Request, response: Response, identity: SystemAdminDependency
) -> list[ConfigItem]:
    """批量更新集成配置，保存即生效。

    Args:
        body: 待更新的配置项。
        request: 当前请求。
        response: 禁止缓存配置。
        identity: 通过部署级鉴权的可信身份。

    Returns:
        更新后的配置项列表。
    """
    config_service: ConfigService = request.app.state.config_service
    values = _config_values(body.configs)
    await config_service.update(values, identity.user_id)
    if any(key.startswith(("tavily_", "web_search_")) for key in values):
        registry: ToolRegistry = request.app.state.tool_registry
        registry.configure_web_search(request.app.state.settings)
    response.headers["Cache-Control"] = "no-store"
    return await config_service.list_configs()
