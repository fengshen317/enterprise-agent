"""维护视觉版面解析服务档案池，并为独立 Worker 固化活动档案。"""

import hashlib
import json
from time import monotonic
from typing import Literal
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

import httpx
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import ApplicationError
from app.models.config import IntegrationConfig
from app.models.knowledge import KnowledgeBase
from app.schemas.knowledge_visual_profiles import (
    VisualProfileDraft,
    VisualProfileOption,
    VisualProfilesView,
    VisualProfileTest,
)

LEGACY_PROFILE_KEY = "knowledge-visual-profile"
PROFILE_PREFIX = "knowledge-visual-profile:"
ACTIVE_KEY = "knowledge-visual-active-profile"


class KnowledgeVisualProfiles:
    """系统级视觉解析档案池，数据库默认值优先于部署兼容地址。"""

    def __init__(self, factory: async_sessionmaker[AsyncSession], settings: Settings) -> None:
        """绑定独立数据库会话与部署默认值。"""
        self.factory = factory
        self.deployment_url = settings.knowledge_visual_service_url.rstrip("/")

    @staticmethod
    def _profile_id(profile: VisualProfileDraft) -> str:
        """按模型与修订生成稳定档案键，端点改动必须提升修订号。"""
        identity = f"{profile.model}\x00{profile.revision}".encode()
        return hashlib.sha256(identity).hexdigest()[:32]

    @staticmethod
    def _decode(value: str) -> VisualProfileDraft:
        """验证数据库中保存的视觉服务档案。"""
        try:
            return VisualProfileDraft.model_validate_json(value)
        except ValueError as exc:
            raise ApplicationError("KNOWLEDGE_VISUAL_PROFILE_INVALID", "视觉解析配置无效，请联系管理员", 503) from exc

    async def view(self) -> VisualProfilesView:
        """读取所有档案、默认选择和旧版单档案兼容值。"""
        async with self.factory() as session:
            rows = await session.scalars(
                select(IntegrationConfig).where(
                    or_(
                        IntegrationConfig.key == LEGACY_PROFILE_KEY,
                        IntegrationConfig.key == ACTIVE_KEY,
                        IntegrationConfig.key.startswith(PROFILE_PREFIX),
                    )
                )
            )
            stored: dict[str, VisualProfileDraft] = {}
            active_profile_id: str | None = None
            legacy_profile: VisualProfileDraft | None = None
            for row in rows:
                if row.key == ACTIVE_KEY:
                    active_profile_id = row.value
                elif row.key == LEGACY_PROFILE_KEY:
                    legacy_profile = self._decode(row.value)
                    stored.setdefault(self._profile_id(legacy_profile), legacy_profile)
                else:
                    stored_profile = self._decode(row.value)
                    stored_id = row.key.removeprefix(PROFILE_PREFIX)
                    if stored_id != self._profile_id(stored_profile):
                        raise ApplicationError(
                            "KNOWLEDGE_VISUAL_PROFILE_INVALID", "视觉解析档案标识不匹配，请联系管理员", 503
                        )
                    stored[stored_id] = stored_profile
            references = await session.execute(
                select(KnowledgeBase.native_visual_profile_id, func.count())
                .where(KnowledgeBase.native_visual_profile_id.is_not(None))
                .group_by(KnowledgeBase.native_visual_profile_id)
            )
            reference_counts = dict(references.tuples().all())

        deployment = (
            VisualProfileDraft(
                url=self.deployment_url,
                model="PP-OCRv5_mobile",
                revision="legacy",
                enabled=True,
            )
            if self.deployment_url
            else None
        )
        deployment_id: str | None
        if deployment is not None:
            deployment_id = self._profile_id(deployment)
        else:
            deployment_id = None
        profile_id: str | None = active_profile_id or (
            self._profile_id(legacy_profile) if legacy_profile else deployment_id
        )
        if profile_id is None and stored:
            profile_id = sorted(stored)[0]
        profile: VisualProfileDraft | None
        source: Literal["deployment", "saved", "unset"]
        if profile_id is not None and profile_id in stored:
            profile = stored[profile_id]
            source = "saved"
        elif (
            profile_id is not None
            and deployment is not None
            and deployment_id is not None
            and profile_id == deployment_id
        ):
            profile = deployment
            source = "deployment"
        else:
            profile = None
            source = "unset"
            profile_id = None

        options = [
            VisualProfileOption(
                id=key, profile=value, source="saved", reference_count=reference_counts.get(key, 0),
            )
            for key, value in sorted(stored.items())
        ]
        if deployment is not None and deployment_id is not None and deployment_id not in stored:
            options.append(VisualProfileOption(
                id=deployment_id, profile=deployment, source="deployment",
                reference_count=reference_counts.get(deployment_id, 0),
            ))
        return VisualProfilesView(
            profile=profile,
            source=source,
            active_profile_id=profile_id,
            profiles=options,
        )

    async def test(self, draft: VisualProfileDraft) -> VisualProfileTest:
        """请求视觉服务健康端点并隐藏上游错误正文。"""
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
        """先测试新修订，再保存档案并原子切换系统默认。"""
        if draft.enabled:
            await self.test(draft)
        profile_id = self._profile_id(draft)
        key = f"{PROFILE_PREFIX}{profile_id}"
        value = json.dumps(draft.model_dump(), ensure_ascii=False, separators=(",", ":"))
        async with self.factory.begin() as session:
            await session.execute(
                insert(IntegrationConfig)
                .values(key=ACTIVE_KEY, value=profile_id, updated_by=user_id)
                .on_conflict_do_nothing(index_elements=[IntegrationConfig.key])
            )
            active = await session.get(IntegrationConfig, ACTIVE_KEY, with_for_update=True)
            if active is None:
                raise ApplicationError("KNOWLEDGE_VISUAL_PROFILE_INVALID", "无法保存视觉模型默认选择", 503)
            row = await session.get(IntegrationConfig, key, with_for_update=True)
            if row is None:
                session.add(IntegrationConfig(key=key, value=value, updated_by=user_id))
            else:
                existing = self._decode(row.value)
                if existing.url != draft.url:
                    raise ApplicationError(
                        "KNOWLEDGE_VISUAL_PROFILE_IMMUTABLE", "更改视觉服务地址时请填写新的配置修订号", 409
                    )
                row.value = value
                row.updated_by = user_id
            active.value = profile_id
            active.updated_by = user_id
        return await self.view()

    async def resolve(self, profile_id: str | None = None) -> tuple[str | None, str | None, str | None]:
        """返回库级指定或系统活动档案，供 Worker 固化到索引运行。"""
        view = await self.view()
        selected_id = profile_id or view.active_profile_id
        if selected_id is None:
            if profile_id is None:
                async with self.factory() as session:
                    active = await session.get(IntegrationConfig, ACTIVE_KEY)
                if active is not None:
                    raise ApplicationError("KNOWLEDGE_VISUAL_PROFILE_INVALID", "活动视觉解析档案不存在", 503)
            return None, None, None
        option = next((item for item in view.profiles if item.id == selected_id), None)
        if option is None:
            raise ApplicationError("KNOWLEDGE_VISUAL_PROFILE_INVALID", "知识库绑定的视觉解析档案不存在", 503)
        profile = option.profile
        if not profile.enabled and profile_id is None:
            return None, profile.model, profile.revision
        return profile.url, profile.model, profile.revision
