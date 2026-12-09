"""维护视觉版面解析服务档案，并为独立 Worker 提供数据库快照。"""

import json
from time import monotonic
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import ApplicationError
from app.models.config import IntegrationConfig
from app.schemas.knowledge_visual_profiles import VisualProfileDraft, VisualProfilesView, VisualProfileTest

PROFILE_KEY = "knowledge-visual-profile"


class KnowledgeVisualProfiles:
    """系统级视觉解析服务配置，数据库值优先于部署默认值。"""

    def __init__(self, factory: async_sessionmaker[AsyncSession], settings: Settings) -> None:
        """绑定独立数据库会话与部署默认值。"""
        self.factory = factory
        self.deployment_url = settings.knowledge_visual_service_url.rstrip("/")

    async def view(self) -> VisualProfilesView:
        """读取当前配置，省略未配置状态的模型信息。"""
        async with self.factory() as session:
            row = await session.get(IntegrationConfig, PROFILE_KEY)
        if row is None:
            profile = VisualProfileDraft(
                url=self.deployment_url, model="PP-OCRv5_mobile", revision="legacy", enabled=True,
            ) if self.deployment_url else None
            return VisualProfilesView(profile=profile, source="deployment" if profile else "unset")
        try:
            profile = VisualProfileDraft.model_validate_json(row.value)
        except ValueError as exc:
            raise ApplicationError("KNOWLEDGE_VISUAL_PROFILE_INVALID", "视觉解析配置无效，请重新保存", 503) from exc
        return VisualProfilesView(profile=profile, source="saved")

    async def test(self, draft: VisualProfileDraft) -> VisualProfileTest:
        """请求配置服务的健康端点并隐藏上游错误正文。"""
        started = monotonic()
        try:
            parsed = urlsplit(draft.url)
            health_url = urlunsplit((parsed.scheme, parsed.netloc, "/health", "", ""))
            async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                response = await client.get(health_url)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise ApplicationError("KNOWLEDGE_VISUAL_UNAVAILABLE", "视觉解析服务连接失败", 502) from exc
        return VisualProfileTest(ok=True, latency_ms=int((monotonic() - started) * 1000), message="健康检查通过")

    async def save(self, draft: VisualProfileDraft, user_id: UUID) -> VisualProfilesView:
        """先验证服务可达，再保存并供之后领取的任务使用。"""
        if draft.enabled:
            await self.test(draft)
        value = json.dumps(draft.model_dump(), ensure_ascii=False, separators=(",", ":"))
        async with self.factory.begin() as session:
            row = await session.get(IntegrationConfig, PROFILE_KEY, with_for_update=True)
            if row is None:
                session.add(IntegrationConfig(key=PROFILE_KEY, value=value, updated_by=user_id))
            else:
                row.value = value
                row.updated_by = user_id
        return await self.view()

    async def resolve(self) -> tuple[str | None, str | None, str | None]:
        """返回解析服务地址、模型和修订，供 Worker 在领取任务时固化。"""
        async with self.factory() as session:
            row = await session.get(IntegrationConfig, PROFILE_KEY)
        if row is None:
            return (self.deployment_url or None, "deployment" if self.deployment_url else None, "legacy")
        try:
            profile = VisualProfileDraft.model_validate_json(row.value)
        except ValueError as exc:
            raise ApplicationError("KNOWLEDGE_VISUAL_PROFILE_INVALID", "视觉解析配置无效，请联系管理员", 503) from exc
        if not profile.enabled:
            return None, profile.model, profile.revision
        return profile.url, profile.model, profile.revision
