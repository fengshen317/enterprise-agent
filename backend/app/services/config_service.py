"""部署级 API 配置，数据库覆盖值优先于环境变量。"""

import asyncio
import hashlib
import json
import logging
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, SecretStr, ValidationError
from sqlalchemy import Select, delete, exists, func, or_, select, true
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from app.core.config import Settings
from app.core.errors import ApplicationError
from app.core.secret_files import cipher_for
from app.models.config import IntegrationConfig
from app.models.conversation import Conversation, Run
from app.models.knowledge import KnowledgeBase
from app.schemas.model_profiles import (
    ENTERPRISE_SELECTION_PREFIX,
    EnterpriseModelOption,
    ModelProfileDraft,
    ModelProfileEdit,
    ModelProfileFields,
    ModelProfileView,
    ModelSelection,
)
from app.services.accounts import MAX_MEMBER_PASSWORD_LENGTH, MIN_MEMBER_PASSWORD_LENGTH
from app.services.embedding_profiles import EmbeddingProfiles
from app.services.model_discovery import (
    CapabilityChange,
    CapabilityOptions,
    CatalogConnection,
    MediaDraft,
    MediaView,
    ModelOption,
    image_generator,
    is_reranker_model,
    parsing_defaults,
)

logger = logging.getLogger(__name__)
ENCRYPTED_PREFIX = "fernet:v1:"
MEMBER_INITIAL_PASSWORD_KEY = "member_initial_password"
LEGACY_NUMERIC_KEYS = {
    "model_timeout_seconds",
    "model_max_tokens",
    "web_search_timeout_seconds",
    "web_search_max_results",
}
MANAGED_KEYS: dict[str, tuple[bool, str]] = {
    "llm_provider": (False, "语言模型供应商"),
    "deepseek_api_key": (True, "DeepSeek API Key"),
    "deepseek_model": (False, "DeepSeek 模型 ID"),
    "llm_base_url": (False, "兼容接口地址"),
    "llm_model": (False, "兼容接口模型 ID"),
    "llm_api_key": (True, "兼容接口 API Key"),
    "llm_vision_model": (False, "兼容接口图文模型 ID"),
    "model_timeout_seconds": (False, "模型超时（秒）"),
    "model_max_tokens": (False, "最大 Token 数"),
    "tavily_api_key": (True, "Tavily API Key"),
    "web_search_timeout_seconds": (False, "搜索超时（秒）"),
    "web_search_max_results": (False, "搜索返回条数"),
    MEMBER_INITIAL_PASSWORD_KEY: (True, "统一初始密码"),
}
ConfigGroup = Literal["llm", "search"]
SEARCH_KEYS = frozenset({"tavily_api_key", "web_search_timeout_seconds", "web_search_max_results"})
PROFILE_PREFIX = "llm-profile:"
PROVIDER_PREFIX = "provider-key:"
MEDIA_PREFIX = "media-model:"
IMAGE_GRANT_PREFIX = "worker-image:"
VISION_ROLES = ["vision", "multimodal", "ocr"]
MEDIA_ROLES = {
    "OCR": ["ocr"], "视觉": VISION_ROLES, "多模态": VISION_ROLES,
    "视频": ["video"], "语音识别": ["asr"], "语音合成": ["tts"],
}
IMAGE_DEFAULTS = ("task-default:ocr", "task-default:vision", "task-default:multimodal")
ENTERPRISE_POOL_PREFIX = "llm-pool:"
ACTIVE_PROFILE_KEY = "llm-active-profile"
PERSONAL_PROFILE_PREFIX = "personal-model:"
PERSONAL_ACTIVE_PREFIX = "personal-active:"
MODEL_CONNECTION_KEYS = frozenset({
    "llm_provider", "deepseek_model", "deepseek_api_key",
    "llm_base_url", "llm_model", "llm_vision_model", "llm_api_key",
})
SECRET_KEYS = tuple(key for key, (secret, _) in MANAGED_KEYS.items() if secret)


class ConfigItem(BaseModel):
    """管理员可见的非敏感配置和凭据状态。"""

    key: str
    value_masked: str
    is_secret: bool
    description: str
    updated_at: str | None = None
    updated_by: str | None = None


class ConfigService:
    """验证并原子更新部署配置，供后续运行读取。"""

    def __init__(self, factory: async_sessionmaker[AsyncSession], settings: Settings) -> None:
        """绑定会话工厂和当前进程的运行配置。"""
        self._factory = factory
        self._settings = settings
        self._lock = asyncio.Lock()
        self._loaded = False

    async def _cipher(self, *, create: bool) -> Fernet:
        """文件读写放在线程中，统一屏蔽底层密钥路径。"""
        try:
            path = self._settings.integration_config_key_file
            try:
                return await asyncio.to_thread(cipher_for, path, create=False)
            except FileNotFoundError:
                if not create:
                    raise
            # 模型单独保存但尚未启用时，也需要保护其密文对应的密钥。
            async with self._factory() as session:
                has_ciphertext = await session.scalar(select(exists().where(
                    or_(
                        IntegrationConfig.key.in_(SECRET_KEYS), IntegrationConfig.key.startswith(PROFILE_PREFIX),
                        IntegrationConfig.key.startswith(PERSONAL_PROFILE_PREFIX),
                        IntegrationConfig.key.startswith(MEDIA_PREFIX),
                        IntegrationConfig.key.startswith(PROVIDER_PREFIX),
                    ),
                    IntegrationConfig.value.startswith(ENCRYPTED_PREFIX),
                )))
                has_run_ciphertext = await session.scalar(select(exists().where(Run.model_connection.is_not(None))))
            if has_ciphertext or has_run_ciphertext:
                raise FileNotFoundError("配置加密密钥缺失")
            return await asyncio.to_thread(cipher_for, path, create=True)
        except (OSError, ValueError) as exc:
            raise ApplicationError("CONFIG_KEY_UNAVAILABLE", "无法读取集成配置加密密钥，请检查部署文件", 503) from exc

    def _apply(self, candidate: Settings, keys: dict[str, str]) -> None:
        """在事务提交后一次性切换运行时配置。"""
        for key in keys:
            setattr(self._settings, key, getattr(candidate, key))

    def _validate(self, values: dict[str, str], *, enforce_profile: bool, base: Settings | None = None) -> Settings:
        """验证输入类型和供应商地址，拦截密钥跨服务复用。"""
        current = base or self._settings
        password = values.get(MEMBER_INITIAL_PASSWORD_KEY)
        if password is not None and not (
            MIN_MEMBER_PASSWORD_LENGTH <= len(password) <= MAX_MEMBER_PASSWORD_LENGTH and password.strip()
        ):
            raise ApplicationError("INITIAL_PASSWORD_INVALID", "统一初始密码需为 8 至 128 个字符，且不能全为空白", 422)
        try:
            candidate = Settings.model_validate({**current.model_dump(), **values})
            # 成员密码单独保存时不依赖模型配置是否齐备。
            if values.keys() == {MEMBER_INITIAL_PASSWORD_KEY}:
                return candidate
            if "llm_base_url" in values or candidate.llm_provider == "openai_compatible":
                url = urlsplit(candidate.llm_base_url)
                _ = url.port
                if (
                    url.scheme not in {"http", "https"}
                    or not url.hostname
                    or url.username is not None
                    or url.password is not None
                    or url.query
                    or url.fragment
                    or any(ch.isspace() for ch in candidate.llm_base_url)
                ):
                    raise ValueError("模型地址不是有效的 API Base URL")
        except (ValidationError, ValueError) as exc:
            raise ApplicationError(
                "CONFIG_VALUE_INVALID", "配置参数无效，请检查模型地址、超时和 Token 范围", 422
            ) from exc
        if not enforce_profile:
            return candidate
        if candidate.llm_provider == "openai_compatible" and not candidate.llm_model:
            raise ApplicationError("CONFIG_MODEL_REQUIRED", "请填写兼容接口的模型 ID", 422)
        if (
            "llm_base_url" in values
            and "llm_api_key" not in values
            and self._settings.llm_api_key.get_secret_value()
            and candidate.llm_base_url.rstrip("/") != self._settings.llm_base_url.rstrip("/")
        ):
            raise ApplicationError("CONFIG_LLM_KEY_REQUIRED", "变更模型地址时，请重新填写或清除对应 API Key", 422)
        return candidate

    async def load(self) -> None:
        """还原全部有效覆盖值，并把历史明文密钥迁移为密文。"""
        async with self._factory.begin() as session:
            rows = (
                await session.scalars(
                    select(IntegrationConfig).where(IntegrationConfig.key.in_(tuple(MANAGED_KEYS))).with_for_update()
                )
            ).all()
            secret_rows = [row for row in rows if MANAGED_KEYS[row.key][0] and row.value]
            cipher = (
                await self._cipher(create=not any(row.value.startswith(ENCRYPTED_PREFIX) for row in secret_rows))
                if secret_rows
                else None
            )
            values = {row.key: row.value for row in rows}
            if cipher is not None:
                for row in secret_rows:
                    if row.value.startswith(ENCRYPTED_PREFIX):
                        try:
                            values[row.key] = cipher.decrypt(row.value.removeprefix(ENCRYPTED_PREFIX).encode()).decode()
                        except InvalidToken as exc:
                            raise ApplicationError("CONFIG_KEY_UNAVAILABLE", "集成配置密钥无法解密", 503) from exc
                    else:
                        row.value = ENCRYPTED_PREFIX + cipher.encrypt(row.value.encode()).decode()
            for key in LEGACY_NUMERIC_KEYS & values.keys():
                try:
                    self._validate({key: values[key]}, enforce_profile=False)
                except ApplicationError:
                    # 旧接口允许保存任意字符串，保留其他值并让管理员修复该项。
                    values.pop(key)
                    logger.warning("config_legacy_value_invalid", extra={"key": key})
            candidate = self._validate(values, enforce_profile=False)
            if self._settings.knowledge_native_enabled:
                await self._sync_image_grants(session)
        self._apply(candidate, values)
        self._loaded = True
        logger.info("config_loaded", extra={"count": len(values)})

    async def _ensure_loaded(self) -> None:
        """加载失败时校验旧密钥，避免写入新密文后丢失旧配置。"""
        if not self._loaded:
            await self.load()

    @staticmethod
    def _normalize(values: dict[str, str], allowed: set[str]) -> dict[str, str]:
        """统一检查保存和测试提交的配置值。"""
        if not values.keys() <= allowed:
            raise ApplicationError("CONFIG_KEY_UNKNOWN", "存在不可管理的配置项", 422)
        if any(ch in values.get(MEMBER_INITIAL_PASSWORD_KEY, "") for ch in "\r\n\0"):
            raise ApplicationError("INITIAL_PASSWORD_INVALID", "统一初始密码需为单行文本", 422)
        # 密码原样保存，其他配置继续沿用原有的首尾空白处理。
        normalized = {
            key: value if key == MEMBER_INITIAL_PASSWORD_KEY else value.strip() for key, value in values.items()
        }
        if any(any(ch in value for ch in "\r\n\0") for value in normalized.values()):
            raise ApplicationError("CONFIG_VALUE_INVALID", "配置值不能包含控制字符", 422)
        return normalized

    async def settings_for_test(self, group: ConfigGroup, values: dict[str, str]) -> Settings:
        """按组构造独立快照，仅在地址匹配时复用已保存的模型密钥。"""
        allowed = (
            set(SEARCH_KEYS) if group == "search" else MANAGED_KEYS.keys() - SEARCH_KEYS - {MEMBER_INITIAL_PASSWORD_KEY}
        )
        values = self._normalize(values, allowed)
        async with self._lock:
            await self._ensure_loaded()
            return self._validate(values, enforce_profile=group == "llm")

    async def _write(self, session: AsyncSession, values: dict[str, str], user_id: UUID) -> None:
        """把配置值及对应的模型标识一起写入同一事务。"""
        updated_at = datetime.now(UTC)
        statement = insert(IntegrationConfig).values([
            {"key": key, "value": value, "updated_by": user_id, "updated_at": updated_at}
            for key, value in values.items()
        ])
        await session.execute(statement.on_conflict_do_update(
            index_elements=[IntegrationConfig.key],
            set_={
                "value": statement.excluded.value,
                "updated_by": statement.excluded.updated_by,
                "updated_at": statement.excluded.updated_at,
            },
        ))

        if self._settings.knowledge_native_enabled and any(
            key.startswith((MEDIA_PREFIX, PROFILE_PREFIX, ENTERPRISE_POOL_PREFIX)) or key in IMAGE_DEFAULTS
            for key in values
        ):
            await self._sync_image_grants(session)

    async def _image_cipher(self, *, create: bool) -> Fernet:
        """只由 API 在共享卷创建独立密钥，解析进程不接触主密钥。"""
        path = self._settings.knowledge_embedding_config_key_file.with_name("worker-image.key")
        try:
            return await asyncio.to_thread(cipher_for, path, create=create)
        except (ValueError, OSError) as exc:
            raise ApplicationError("IMAGE_KEY_UNAVAILABLE", "无法读取图像解析密钥，请检查知识库配置卷", 503) from exc

    async def _sync_image_grants(self, session: AsyncSession) -> None:
        """升级启动及配置变更时只同步允许解析的连接，与授权变更同事务提交。"""
        # 多个 API 实例的授权快照需串行刷新，避免旧事务清除其他实例新授予的连接。
        if session.get_bind().dialect.name == "postgresql":
            await session.execute(select(func.pg_advisory_xact_lock(func.hashtext(IMAGE_GRANT_PREFIX))))
        defaults = set(await session.scalars(select(IntegrationConfig.value).where(
            IntegrationConfig.key.in_(IMAGE_DEFAULTS), IntegrationConfig.value != "",
        )))
        # 轮换使用批量 upsert，当前会话的身份映射可能仍缓存旧密文。
        rows = list(await session.scalars(self._open_enterprise_profiles().execution_options(populate_existing=True)))
        if defaults:
            rows.extend(await session.scalars(select(IntegrationConfig).where(
                IntegrationConfig.key.in_([MEDIA_PREFIX + uid for uid in defaults]),
            ).execution_options(populate_existing=True)))
        grants: dict[str, str] = {}
        if rows:
            master = await self._cipher(create=False)
            worker = await self._image_cipher(create=True)
            for row in rows:
                if row.key.startswith(PROFILE_PREFIX):
                    draft = self._decode_profile(row, master)
                    if not draft.vision_model_id or not draft.base_url:
                        continue
                    media = MediaDraft(url=draft.base_url, model=draft.vision_model_id,
                                       kind="多模态", api_key=draft.api_key)
                else:
                    raw = master.decrypt(row.value.removeprefix(ENCRYPTED_PREFIX).encode())
                    media = MediaDraft.model_validate_json(raw)
                    if media.kind not in ("OCR", "视觉", "多模态"):
                        continue
                # 绑定原档案密文，旧版本回滚或并发更新后不得误用过期凭据。
                digest = hashlib.sha256(row.value.encode()).hexdigest()
                payload = {**media.model_dump(), "api_key": media.api_key.get_secret_value()}
                grants[IMAGE_GRANT_PREFIX + digest[:48]] = worker.encrypt(
                    json.dumps([row.key, digest, payload]).encode()
                ).decode()
        await session.execute(delete(IntegrationConfig).where(
            IntegrationConfig.key.startswith(IMAGE_GRANT_PREFIX), IntegrationConfig.key.not_in(list(grants)),
        ))
        if grants:
            statement = insert(IntegrationConfig).values([{"key": k, "value": v} for k, v in grants.items()])
            await session.execute(statement.on_conflict_do_update(
                index_elements=[IntegrationConfig.key], set_={"value": statement.excluded.value},
            ))

    async def _worker_image(self, session: AsyncSession, row: IntegrationConfig) -> MediaDraft:
        """校验授权副本与当前企业档案匹配，缺失时拒绝使用旧凭据。"""
        digest = hashlib.sha256(row.value.encode()).hexdigest()
        grant = await session.get(IntegrationConfig, IMAGE_GRANT_PREFIX + digest[:48])
        if grant:
            cipher = await self._image_cipher(create=False)
            try:
                key, version, payload = json.loads(cipher.decrypt(grant.value.encode()))
                if key == row.key and version == digest:
                    return MediaDraft.model_validate(payload)
            except (InvalidToken, ValueError, TypeError) as exc:
                raise ApplicationError("IMAGE_GRANT_INVALID", "图像解析授权无法解密，请检查知识库配置卷", 503) from exc
        raise ApplicationError("IMAGE_MODEL_UNAVAILABLE", "图像解析授权不可用，请核对企业模型配置", 409)

    async def _stored_config(self, values: dict[str, str]) -> dict[str, str]:
        """加密当前配置中的非空凭据，供保存和模型切换复用。"""
        secrets = {key: value for key, value in values.items() if key in SECRET_KEYS and value}
        if not secrets:
            return values.copy()
        cipher = await self._cipher(create=True)
        return {**values, **{
            key: ENCRYPTED_PREFIX + cipher.encrypt(value.encode()).decode() for key, value in secrets.items()
        }}

    async def update(self, values: dict[str, str], user_id: UUID) -> None:
        """整批校验并保存，避免供应商参数只写入一部分。"""
        values = self._normalize(values, set(MANAGED_KEYS))
        async with self._lock:
            await self._ensure_loaded()
            candidate = self._validate(values, enforce_profile=True)
            stored = await self._stored_config(values)
            connection_changed = any(
                getattr(self._settings, key) != getattr(candidate, key) for key in values.keys() & MODEL_CONNECTION_KEYS
            )
            async with self._factory.begin() as session:
                await self._write(session, stored, user_id)
                if connection_changed:
                    await session.execute(delete(IntegrationConfig).where(IntegrationConfig.key == ACTIVE_PROFILE_KEY))
            self._apply(candidate, values)
            logger.info("config_updated", extra={"keys": list(values)})

    @staticmethod
    def _profile_view(
        profile: ModelProfileDraft, profile_id: UUID, active: bool, available_to_members: bool = False,
        reference_count: int = 0,
    ) -> ModelProfileView:
        """转换为可公开给管理页面的模型选项。"""
        return ModelProfileView(
            **profile.model_dump(exclude={"api_key"}),
            id=profile_id,
            active=active,
            available_to_members=available_to_members,
            reference_count=reference_count,
            has_api_key=bool(profile.api_key.get_secret_value().strip()),
        )

    @staticmethod
    def _decode_profile(row: IntegrationConfig, cipher: Fernet) -> ModelProfileDraft:
        """读取加密模型记录，并为密钥不匹配提供固定错误提示。"""
        try:
            if not row.value.startswith(ENCRYPTED_PREFIX):
                raise ValueError("模型记录缺少加密标识")
            encoded = row.value.removeprefix(ENCRYPTED_PREFIX).encode()
            return ModelProfileDraft.model_validate_json(cipher.decrypt(encoded))
        except (InvalidToken, ValueError) as exc:
            raise ApplicationError("MODEL_PROFILE_UNAVAILABLE", "已保存模型无法读取，请检查集成配置密钥", 503) from exc

    async def list_model_profiles(self, user_id: UUID | None = None) -> list[ModelProfileView]:
        """列出管理端模型选项和当前选中的默认项。"""
        async with self._lock, self._factory() as session:
            prefix = PERSONAL_PROFILE_PREFIX if user_id else PROFILE_PREFIX
            active_key = PERSONAL_ACTIVE_PREFIX + user_id.hex if user_id else ACTIVE_PROFILE_KEY
            active = await session.get(IntegrationConfig, active_key)
            rows = (await session.scalars(
                select(IntegrationConfig).where(
                    IntegrationConfig.key.startswith(prefix),
                    IntegrationConfig.updated_by == user_id if user_id else true(),
                )
                .order_by(IntegrationConfig.updated_at.desc(), IntegrationConfig.key)
            )).all()
            if not rows:
                return []
            opened = set() if user_id else set(await session.scalars(
                self._open_enterprise_profiles().with_only_columns(IntegrationConfig.key),
            ))
            reference_counts: dict[UUID, int] = {}
            if user_id is None:
                references = await session.execute(
                    select(KnowledgeBase.answer_model_profile_id, KnowledgeBase.reranker_model_profile_id).where(
                        or_(KnowledgeBase.answer_model_profile_id.is_not(None),
                            KnowledgeBase.reranker_model_profile_id.is_not(None))
                    )
                )
                for answer_id, reranker_id in references:
                    profile_ids = {profile_id for profile_id in (answer_id, reranker_id) if profile_id is not None}
                    for profile_id in profile_ids:
                        reference_counts[profile_id] = reference_counts.get(profile_id, 0) + 1
            cipher = await self._cipher(create=False)
            return [self._profile_view(
                self._decode_profile(row, cipher),
                UUID(row.key.removeprefix(prefix)),
                active is not None and active.value == row.key.removeprefix(prefix),
                row.key in opened,
                reference_counts.get(UUID(row.key.removeprefix(prefix)), 0),
            ) for row in rows]

    @staticmethod
    def _open_enterprise_profiles() -> Select[tuple[IntegrationConfig]]:
        """只返回已获准供成员使用的企业档案。

        Returns:
            在一次查询里核对开放状态和档案存在性的语句。
        """
        availability = aliased(IntegrationConfig)
        flag_key = func.replace(IntegrationConfig.key, PROFILE_PREFIX, ENTERPRISE_POOL_PREFIX)
        return select(IntegrationConfig).join(availability, availability.key == flag_key).where(
            IntegrationConfig.key.startswith(PROFILE_PREFIX), availability.value == "true",
        )

    async def list_open_enterprise_models(self, *, include_rerank: bool = False) -> list[EnterpriseModelOption]:
        """列出独立于企业默认的开放模型。

        Returns:
            仅含模型 ID 和名称的成员选项。
        """
        async with self._lock, self._factory() as session:
            rows = (await session.scalars(self._open_enterprise_profiles().order_by(
                IntegrationConfig.updated_at.desc(), IntegrationConfig.key,
            ))).all()
            if not rows:
                return []
            cipher = await self._cipher(create=False)
            options = []
            for row in rows:
                draft = self._decode_profile(row, cipher)
                if not include_rerank and is_reranker_model(draft.model_id):
                    continue
                options.append(EnterpriseModelOption(
                    id=UUID(row.key.removeprefix(PROFILE_PREFIX)), name=draft.name, model_id=draft.model_id,
                ))
            return options

    async def settings_for_enterprise_profile(
        self, profile_id: UUID, *, base: Settings | None = None, require_available: bool = True,
    ) -> Settings:
        """读取企业模型档案；库配置保存时要求开放，已绑定库可沿用停用档案。"""
        async with self._lock, self._factory() as session:
            key = f"{PROFILE_PREFIX}{profile_id}"
            row = await session.scalar(self._open_enterprise_profiles().where(IntegrationConfig.key == key))
            if row is None and not require_available:
                row = await session.get(IntegrationConfig, key)
            if row is None:
                raise ApplicationError("ENTERPRISE_MODEL_UNAVAILABLE", "该企业模型已不可选，请重新选择模型", 409)
            draft = self._decode_profile(row, await self._cipher(create=False))
            return self._validate(draft.config_values(), enforce_profile=True, base=base)

    async def set_model_availability(self, profile_id: UUID, available: bool, user_id: UUID) -> None:
        """单独保存开放标记，以兼容已有档案及旧版本的密文结构。

        Args:
            profile_id: 企业档案标识。
            available: 是否供成员选择。
            user_id: 已授权系统管理员标识。
        """
        async with self._lock, self._factory.begin() as session:
            profile = await session.get(IntegrationConfig, f"{PROFILE_PREFIX}{profile_id}", with_for_update=True)
            if profile is None:
                raise ApplicationError("MODEL_PROFILE_NOT_FOUND", "找不到这个企业模型", 404)
            await self._write(
                session, {f"{ENTERPRISE_POOL_PREFIX}{profile_id}": "true" if available else "false"}, user_id,
            )

    async def capabilities(self, *, admin: bool = False) -> CapabilityOptions:
        """解析管理员接入的媒体连接及明确开放给成员的企业档案。"""
        options: list[ModelOption] = []
        for media in await self.media_models():
            if image_generator(media.model):
                continue
            identifier = uuid5(NAMESPACE_URL, json.dumps([media.url, media.kind, media.model])).hex
            options.append(ModelOption(id=identifier, name=media.model, roles=MEDIA_ROLES[media.kind],
                                       address=media.url if admin else None,
                                       credential_ref="media:" + identifier if admin and media.has_key else None))
        allowed: set[str] = set()
        for profile in await self.list_model_profiles():
            if not profile.available_to_members:
                continue
            allowed.add(profile.id.hex)
            address = profile.base_url if admin else None
            options.append(ModelOption(id=profile.id.hex, name=profile.name, roles=["rerank"], address=address))
            if profile.vision_model_id and not image_generator(profile.vision_model_id):
                options.append(ModelOption(id=profile.id.hex, name=profile.vision_model_id,
                                           roles=VISION_ROLES, address=address))
        async with self._factory() as session:
            rows = await session.scalars(
                select(IntegrationConfig).where(IntegrationConfig.key.startswith("task-default:"))
            )
            defaults = {row.key.split(":")[1]: row.value for row in rows if row.value}
        if not admin:
            # 老媒体档案仅供管理端维护，只有明确选作企业默认后才开放给知识库。
            defaults = parsing_defaults(defaults, options)
            allowed.update(defaults.values())
            options = [item for item in options if item.id in allowed]
        # 兼容旧版两个默认值，优先保留深度解析使用的有效档案。
        valid = parsing_defaults(defaults, options)
        visual = valid.get("multimodal") or valid.get("vision")
        if visual:
            defaults.update(vision=visual, multimodal=visual)
        providers: dict[str, str] = {}
        if admin:
            async with self._factory() as session:
                connections = (await session.scalars(
                    select(IntegrationConfig).where(IntegrationConfig.key.startswith(PROVIDER_PREFIX))
                )).all()
            if connections:
                cipher = await self._cipher(create=False)
                for connection in connections:
                    providers[self._provider(connection, cipher).url] = connection.key
        return CapabilityOptions(options=options, defaults=defaults, providers=providers)

    async def change_capability(self, change: CapabilityChange, user_id: UUID) -> None:
        """拒绝跨用途档案或个人凭据，空值明确撤销默认值。"""
        if change.profile and not any(
            opt.id == change.profile and change.role in opt.roles
            for opt in (await self.capabilities(admin=True)).options
        ):
            raise ApplicationError("INVALID_MODEL_ROLE", "模型不可用或不支持此用途", 422)
        async with self._lock, self._factory.begin() as session:
            # 同步清空旧入口，避免撤销后旧授权重新生效。
            roles = ("vision", "multimodal") if change.role in ("vision", "multimodal") else (change.role,)
            await self._write(session, {"task-default:" + role: change.profile or "" for role in roles}, user_id)

    async def image_connection(self, identifier: str, role: str) -> MediaDraft:
        """只为后台解析临时解密企业凭据，运行时重新检查用途和开放状态。"""
        uid = UUID(hex=identifier)
        async with self._factory() as session:
            row = await session.get(IntegrationConfig, MEDIA_PREFIX + uid.hex)
            if row is not None:
                if self._settings.knowledge_native_enabled:
                    media = await self._worker_image(session, row)
                else:
                    cipher = await self._cipher(create=False)
                    payload = cipher.decrypt(row.value.removeprefix(ENCRYPTED_PREFIX).encode())
                    media = MediaDraft.model_validate_json(payload)
                # 多模态档案可同时承担视觉任务，但撤销最后一个兼容默认用途后必须立即失效。
                roles = MEDIA_ROLES[media.kind]
                if role in roles and not image_generator(media.model):
                    allowed = await session.scalar(select(IntegrationConfig.key).where(
                        IntegrationConfig.key.in_([key for key in IMAGE_DEFAULTS if key.split(":")[1] in roles]),
                        IntegrationConfig.value == identifier,
                    ))
                    if allowed:
                        return media
            else:
                row = await session.scalar(self._open_enterprise_profiles().where(
                    IntegrationConfig.key == PROFILE_PREFIX + str(uid)))
                if row and role in VISION_ROLES:
                    if self._settings.knowledge_native_enabled:
                        return await self._worker_image(session, row)
                    draft = self._decode_profile(row, await self._cipher(create=False))
                    if draft.vision_model_id and draft.base_url:
                        return MediaDraft(url=draft.base_url, model=draft.vision_model_id,
                                          kind="多模态", api_key=draft.api_key)
        raise ApplicationError(
            "IMAGE_MODEL_UNAVAILABLE", f"图片模型未获企业授权或不支持用途（{role}），请检查企业默认模型和库设置", 409,
        )

    @staticmethod
    def _provider(row: IntegrationConfig, cipher: Fernet) -> CatalogConnection:
        """读取企业连接，避免向客户端返回解密错误细节。"""
        try:
            raw = cipher.decrypt(row.value.removeprefix(ENCRYPTED_PREFIX).encode())
            return CatalogConnection.model_validate_json(raw)
        except (InvalidToken, ValueError) as exc:
            raise ApplicationError("INVALID_PROVIDER", "企业连接无法解密", 503) from exc

    @staticmethod
    def provider_id(url: str) -> str:
        """地址包含网关路径，避免同域不同租户共用凭据。"""
        return PROVIDER_PREFIX + hashlib.sha256(url.rstrip("/").encode()).hexdigest()[:48]

    async def check_provider(
        self, session: AsyncSession, url: str, secret: SecretStr,
    ) -> None:
        """阻止旧页面或并发保存把已轮换的密钥写回单个档案。"""
        if not url:
            return
        row = await session.get(IntegrationConfig, self.provider_id(url), with_for_update=True)
        if row:
            current = self._provider(row, await self._cipher(create=False))
            if current.url != url.rstrip("/") or current.api_key != secret:
                raise ApplicationError("PROVIDER_CHANGED", "请使用服务商统一密钥，刷新后重试", 409)

    async def rotate_provider_key(
        self, embeddings: EmbeddingProfiles, url: str, secret: SecretStr, user_id: UUID, *, create: bool = False,
    ) -> int:
        """以完整服务地址为边界，原子轮换企业密钥并同步活跃问答配置。"""
        async with self._lock:
            await self._ensure_loaded()
            provider_id = self.provider_id(url)
            active_changed = False
            async with self._factory.begin() as session:
                active = await session.get(IntegrationConfig, ACTIVE_PROFILE_KEY, with_for_update=True)
                updates = await embeddings.rotate_provider(session, url, secret)
                rows = (await session.scalars(select(IntegrationConfig).where(or_(
                    IntegrationConfig.key.startswith(PROFILE_PREFIX),
                    IntegrationConfig.key.startswith(MEDIA_PREFIX),
                )).order_by(IntegrationConfig.key).with_for_update())).all()
                if rows:
                    cipher = await self._cipher(create=False)
                    for row in rows:
                        if row.key.startswith(PROFILE_PREFIX):
                            profile = self._decode_profile(row, cipher)
                            if profile.provider != "openai_compatible" or profile.base_url.rstrip("/") != url:
                                continue
                            if not profile.api_key.get_secret_value():
                                continue
                            payload = profile.model_dump(exclude={"api_key"})
                            if active and row.key == PROFILE_PREFIX + active.value:
                                active_changed = True
                        else:
                            raw = cipher.decrypt(row.value.removeprefix(ENCRYPTED_PREFIX).encode())
                            media = MediaDraft.model_validate_json(raw)
                            if media.url != url or not media.api_key.get_secret_value():
                                continue
                            payload = media.model_dump(exclude={"api_key"})
                        payload["api_key"] = secret.get_secret_value()
                        updates[row.key] = ENCRYPTED_PREFIX + cipher.encrypt(json.dumps(payload).encode()).decode()
                count = len(updates)
                existing = await session.get(IntegrationConfig, provider_id, with_for_update=True)
                if create and (existing or count):
                    raise ApplicationError("PROVIDER_EXISTS", "已有同址连接，请从服务商列表更换密钥", 409)
                if not create and not count and not existing:
                    raise ApplicationError("INVALID_PROVIDER", "当前地址没有可更新的企业连接", 409)
                cipher = await self._cipher(create=True)
                data = json.dumps({"url": url, "api_key": secret.get_secret_value()}).encode()
                updates[provider_id] = ENCRYPTED_PREFIX + cipher.encrypt(data).decode()
                if active_changed:
                    updates.update(await self._stored_config({"llm_api_key": secret.get_secret_value()}))
                await self._write(session, updates, user_id)
            if active_changed:
                self._settings.llm_api_key = secret
            return count

    async def provider_key(self, source: str, url: str) -> SecretStr:
        """只允许同一兼容服务复用企业档案，个人档案不参与解析。"""
        if source == self.provider_id(url):
            async with self._factory() as session:
                row = await session.get(IntegrationConfig, source)
                if row:
                    provider = self._provider(row, await self._cipher(create=False))
                    if provider.url == url:
                        return provider.api_key
        kind, _, identifier = source.partition(":")
        if kind in ("media", "enterprise"):
            try:
                uid = UUID(identifier)
            except ValueError as exc:
                raise ApplicationError("INVALID_PROVIDER", "无效的企业连接", 422) from exc
            key = MEDIA_PREFIX + uid.hex if kind == "media" else PROFILE_PREFIX + str(uid)
            async with self._factory() as session:
                row = await session.get(IntegrationConfig, key)
                if row:
                    cipher = await self._cipher(create=False)
                    if kind == "media":
                        payload = cipher.decrypt(row.value.removeprefix(ENCRYPTED_PREFIX).encode())
                        media = MediaDraft.model_validate_json(payload)
                        if media.url == url and media.api_key.get_secret_value():
                            return media.api_key
                    else:
                        draft = self._decode_profile(row, cipher)
                        if (draft.provider == "openai_compatible" and draft.base_url.rstrip("/") == url
                                and draft.api_key.get_secret_value()):
                            return draft.api_key
        raise ApplicationError("INVALID_PROVIDER", "企业密钥不可用或服务地址不一致", 422)

    async def save_media(self, draft: MediaDraft, user_id: UUID) -> MediaView:
        """同一地址、用途和模型更新原档案，密钥沿用配置加密机制。"""
        if image_generator(draft.model):
            raise ApplicationError("INVALID_MODEL_ROLE", "绘图模型不支持文档识别，请选择图文对话模型", 422)
        key = MEDIA_PREFIX + uuid5(NAMESPACE_URL, json.dumps([draft.url, draft.kind, draft.model])).hex
        async with self._lock:
            cipher = await self._cipher(create=True)
            payload = {**draft.model_dump(), "api_key": draft.api_key.get_secret_value()}
            encrypted = ENCRYPTED_PREFIX + cipher.encrypt(json.dumps(payload).encode()).decode()
            async with self._factory.begin() as session:
                await self.check_provider(session, draft.url, draft.api_key)
                await self._write(session, {key: encrypted}, user_id)
        return MediaView(url=draft.url, model=draft.model, kind=draft.kind, has_key=bool(payload["api_key"]))

    async def media_models(self) -> list[MediaView]:
        """只返回管理员可见的连接摘要。"""
        async with self._factory() as session:
            rows = (await session.scalars(
                select(IntegrationConfig.value).where(IntegrationConfig.key.startswith(MEDIA_PREFIX))
            )).all()
        if not rows:
            return []
        cipher = await self._cipher(create=False)
        result = []
        for row in rows:
            draft = MediaDraft.model_validate_json(cipher.decrypt(row.removeprefix(ENCRYPTED_PREFIX).encode()))
            result.append(MediaView(
                url=draft.url, model=draft.model, kind=draft.kind, has_key=bool(draft.api_key.get_secret_value()),
            ))
        return result

    async def add_model_profile(
        self, draft: ModelProfileDraft, user_id: UUID, *, personal: bool = False, make_default: bool = False,
    ) -> ModelProfileView:
        """加密保存独立模型配置，等待管理员选择默认项。"""
        profile_id = uuid4()
        values = self._normalize(draft.config_values(), set(MODEL_CONNECTION_KEYS))
        async with self._lock:
            await self._ensure_loaded()
            self._validate(values, enforce_profile=True)
            cipher = await self._cipher(create=True)
            payload = {**draft.model_dump(exclude={"api_key"}), "api_key": draft.api_key.get_secret_value().strip()}
            encrypted = ENCRYPTED_PREFIX + cipher.encrypt(json.dumps(payload).encode()).decode()
            async with self._factory.begin() as session:
                prefix = PERSONAL_PROFILE_PREFIX if personal else PROFILE_PREFIX
                if not personal:
                    await self.check_provider(session, draft.base_url, draft.api_key)
                stored = {f"{prefix}{profile_id}": encrypted}
                if personal and make_default:
                    stored[PERSONAL_ACTIVE_PREFIX + user_id.hex] = str(profile_id)
                await self._write(session, stored, user_id)
        return self._profile_view(draft, profile_id, active=personal and make_default)

    async def _edited_profile(
        self, session: AsyncSession, profile_id: UUID, user_id: UUID, edit: ModelProfileEdit, *, personal: bool,
    ) -> ModelProfileDraft:
        """校验归属并仅在地址匹配时复用原凭据，避免将密钥发往其他供应商。"""
        prefix = PERSONAL_PROFILE_PREFIX if personal else PROFILE_PREFIX
        row = await session.get(IntegrationConfig, f"{prefix}{profile_id}", with_for_update=True)
        if row is None or (personal and row.updated_by != user_id):
            raise ApplicationError("MODEL_PROFILE_NOT_FOUND", "找不到这个模型配置", 404)
        secret = edit.api_key
        if secret is None:
            previous = self._decode_profile(row, await self._cipher(create=False))
            if previous.provider != edit.provider or previous.base_url.rstrip("/") != edit.base_url.rstrip("/"):
                raise ApplicationError("MODEL_PROFILE_KEY_REQUIRED", "更换供应商或地址后请重新填写凭据", 422)
            secret = previous.api_key
        try:
            return ModelProfileDraft.model_validate({**edit.model_dump(exclude={"make_default"}), "api_key": secret})
        except ValidationError as exc:
            raise ApplicationError("MODEL_PROFILE_INVALID", "请检查供应商、模型和凭据", 422) from exc

    async def model_edit_preview(
        self, profile_id: UUID, user_id: UUID, edit: ModelProfileEdit, *, personal: bool = False,
    ) -> ModelProfileDraft:
        """取得连接测试所需的配置，凭据仅在服务端使用。"""
        async with self._lock, self._factory() as session:
            return await self._edited_profile(session, profile_id, user_id, edit, personal=personal)

    async def edit_model_profile(
        self, profile_id: UUID, user_id: UUID, edit: ModelProfileEdit, *, personal: bool = False,
        make_default: bool = False,
    ) -> ModelProfileView:
        """原地更新档案，已启用的部署配置与密文在同一事务中更新。"""
        async with self._lock:
            await self._ensure_loaded()
            async with self._factory.begin() as session:
                draft = await self._edited_profile(session, profile_id, user_id, edit, personal=personal)
                values = self._normalize(draft.config_values(), set(MODEL_CONNECTION_KEYS))
                candidate = self._validate(values, enforce_profile=True)
                prefix = PERSONAL_PROFILE_PREFIX if personal else PROFILE_PREFIX
                active_key = PERSONAL_ACTIVE_PREFIX + user_id.hex if personal else ACTIVE_PROFILE_KEY
                selected = await session.get(IntegrationConfig, active_key, with_for_update=True)
                if not personal:
                    await self.check_provider(session, draft.base_url, draft.api_key)
                active = selected is not None and selected.value == str(profile_id)
                payload = {**draft.model_dump(exclude={"api_key"}), "api_key": draft.api_key.get_secret_value()}
                cipher = await self._cipher(create=False)
                encrypted = ENCRYPTED_PREFIX + cipher.encrypt(json.dumps(payload).encode()).decode()
                stored = {f"{prefix}{profile_id}": encrypted}
                if personal and make_default:
                    stored[active_key] = str(profile_id)
                    active = True
                elif not personal and active:
                    stored.update(await self._stored_config(values))
                await self._write(session, stored, user_id)
                available = False
                if not personal:
                    availability = await session.get(IntegrationConfig, f"{ENTERPRISE_POOL_PREFIX}{profile_id}")
                    available = availability is not None and availability.value == "true"
            if not personal and active:
                self._apply(candidate, values)
        return self._profile_view(draft, profile_id, active, available)

    async def activate_model_profile(self, profile_id: UUID, user_id: UUID, *, personal: bool = False) -> None:
        """原子更新默认模型及其凭据，事务提交后切换后续调用。"""
        async with self._lock:
            await self._ensure_loaded()
            async with self._factory.begin() as session:
                prefix = PERSONAL_PROFILE_PREFIX if personal else PROFILE_PREFIX
                row = await session.get(IntegrationConfig, f"{prefix}{profile_id}")
                if row is None or (personal and row.updated_by != user_id):
                    raise ApplicationError("MODEL_PROFILE_NOT_FOUND", "找不到这个模型配置", 404)
                draft = self._decode_profile(row, await self._cipher(create=False))
                if is_reranker_model(draft.model_id):
                    raise ApplicationError("INVALID_MODEL_ROLE", "专用重排模型不能设为默认语言模型", 422)
                values = self._normalize(draft.config_values(), set(MODEL_CONNECTION_KEYS))
                candidate = self._validate(values, enforce_profile=True)
                if personal:
                    await self._write(session, {PERSONAL_ACTIVE_PREFIX + user_id.hex: str(profile_id)}, user_id)
                    return
                stored = await self._stored_config(values)
                await self._write(session, {**stored, ACTIVE_PROFILE_KEY: str(profile_id)}, user_id)
            self._apply(candidate, values)

    async def follow_shared_model(self, user_id: UUID) -> None:
        """清除当前账号的个人选择，后续请求沿用公共默认模型。"""
        async with self._lock, self._factory.begin() as session:
            await session.execute(delete(IntegrationConfig).where(
                IntegrationConfig.key == PERSONAL_ACTIVE_PREFIX + user_id.hex,
            ))

    async def shared_model_summary(self) -> ModelProfileFields:
        """只构造公共模型的展示字段，凭据始终省略。"""
        async with self._lock:
            await self._ensure_loaded()
            settings = self._settings
            name = settings.active_llm_model
            async with self._factory() as session:
                active = await session.get(IntegrationConfig, ACTIVE_PROFILE_KEY)
                if active is not None:
                    row = await session.get(IntegrationConfig, PROFILE_PREFIX + active.value)
                    if row is not None:
                        name = self._decode_profile(row, await self._cipher(create=False)).name
            # 仅对成员展示名称和模型标识，部署端点及凭据留在服务端。
            return ModelProfileFields(
                name=name,
                provider=settings.llm_provider,
                model_id=settings.active_llm_model,
                vision_model_id=settings.llm_vision_model if settings.llm_provider == "openai_compatible" else "",
            )

    async def _shared_settings(self, session: AsyncSession, base: Settings | None) -> Settings:
        """新请求重新读取企业默认档案，避免其他进程仍沿用本地缓存的密钥。"""
        active = await session.get(IntegrationConfig, ACTIVE_PROFILE_KEY)
        if active:
            row = await session.get(IntegrationConfig, PROFILE_PREFIX + active.value)
            if row:
                draft = self._decode_profile(row, await self._cipher(create=False))
                return self._validate(draft.config_values(), enforce_profile=True, base=base)
        return (base or self._settings).model_copy(deep=True)

    async def settings_for_user(
        self, user_id: UUID, *, base: Settings | None = None, model: ModelSelection | None = None,
    ) -> Settings:
        """返回当前账号的独立配置快照，个人配置读取失败直接报错。"""
        async with self._lock:
            await self._ensure_loaded()
            async with self._factory() as session:
                if model == "shared":
                    return await self._shared_settings(session, base)
                if isinstance(model, str):
                    profile_id = UUID(model.removeprefix(ENTERPRISE_SELECTION_PREFIX))
                    enterprise = await session.scalar(self._open_enterprise_profiles().where(
                        IntegrationConfig.key == f"{PROFILE_PREFIX}{profile_id}",
                    ))
                    if enterprise is None:
                        raise ApplicationError(
                            "ENTERPRISE_MODEL_UNAVAILABLE", "该企业模型已不可选，请重新选择模型", 409,
                        )
                    draft = self._decode_profile(enterprise, await self._cipher(create=False))
                    return self._validate(draft.config_values(), enforce_profile=True, base=base)
                selected = str(model) if model else None
                if selected is None:
                    active = await session.get(IntegrationConfig, PERSONAL_ACTIVE_PREFIX + user_id.hex)
                    if active is None:
                        return await self._shared_settings(session, base)
                    selected = active.value
                row = await session.get(IntegrationConfig, PERSONAL_PROFILE_PREFIX + selected)
                if row is None or row.updated_by != user_id:
                    raise ApplicationError("MODEL_PROFILE_UNAVAILABLE", "个人模型不可用，请重新选择", 503)
            draft = self._decode_profile(row, await self._cipher(create=False))
            return self._validate(draft.config_values(), enforce_profile=True, base=base)

    async def seal_model_connection(self, settings: Settings) -> str:
        """加密本轮连接参数，保证切换默认模型不会影响已提交的运行。"""
        values = {key: getattr(settings, key) for key in MODEL_CONNECTION_KEYS}
        payload = {
            key: value.get_secret_value() if isinstance(value, SecretStr) else value for key, value in values.items()
        }
        # 只保留本轮供应商的凭据，避免把部署的另一组密钥复制到个人运行。
        unused_key = "llm_api_key" if settings.llm_provider == "deepseek" else "deepseek_api_key"
        payload[unused_key] = ""
        return ENCRYPTED_PREFIX + (await self._cipher(create=True)).encrypt(json.dumps(payload).encode()).decode()

    async def schedule_fallback(self, run_id: UUID, primary: Settings) -> Settings | None:
        """仅允许共享默认模型切到已开放的企业对话模型，保留本轮实际连接。"""
        async with self._factory() as session:
            owner = await session.scalar(
                select(Conversation.created_by_user_id).join(Run, Run.conversation_id == Conversation.id)
                .where(Run.id == run_id)
            )
            if not owner or await session.get(IntegrationConfig, PERSONAL_ACTIVE_PREFIX + owner.hex) is not None:
                return None
            shared = await self._shared_settings(session, self._settings)
        keys = ("deepseek_model", "deepseek_api_key") if primary.llm_provider == "deepseek" else (
            "llm_model", "llm_base_url", "llm_api_key",
        )
        if primary.llm_provider != shared.llm_provider or any(getattr(primary, k) != getattr(shared, k) for k in keys):
            return None
        for option in await self.list_open_enterprise_models():
            if option.model_id == primary.active_llm_model or "embed" in option.model_id.lower():
                continue
            spare = await self.settings_for_enterprise_profile(option.id, base=primary)
            sealed = await self.seal_model_connection(spare)
            async with self._factory.begin() as session:
                run = await session.get(Run, run_id)
                if run is None or run.status != "running":
                    return None
                run.model = spare.active_llm_model
                run.model_connection = sealed
            return spare
        return None

    async def settings_for_run(self, run_id: UUID, *, base: Settings | None = None) -> Settings:
        """读取内部加密快照，兼容升级前没有快照的运行。"""
        async with self._factory() as session:
            payload = await session.scalar(select(Run.model_connection).where(Run.id == run_id))
        if payload is None:
            return (base or self._settings).model_copy(deep=True)
        try:
            cipher = await self._cipher(create=False)
            values = json.loads(cipher.decrypt(payload.removeprefix(ENCRYPTED_PREFIX).encode()))
            return self._validate(values, enforce_profile=False, base=base)
        except (InvalidToken, ValueError) as exc:
            raise ApplicationError("MODEL_PROFILE_UNAVAILABLE", "本轮模型配置无法读取，请检查集成密钥", 503) from exc

    async def list_configs(self) -> list[ConfigItem]:
        """读取生效配置和更新时间，密钥只显示有无。"""
        async with self._lock, self._factory() as session:
            await self._ensure_loaded()
            rows = {row.key: row for row in (await session.scalars(select(IntegrationConfig))).all()}
            values = {key: getattr(self._settings, key) for key in MANAGED_KEYS}
        items = []
        for key, (is_secret, description) in MANAGED_KEYS.items():
            row = rows.get(key)
            value = values[key]
            masked = str(value)
            if isinstance(value, SecretStr):
                masked = "已配置" if value.get_secret_value().strip() else ""
            items.append(
                ConfigItem(
                    key=key,
                    value_masked=masked,
                    is_secret=is_secret,
                    description=description,
                    updated_at=row.updated_at.isoformat() if row else None,
                    updated_by=str(row.updated_by) if row and row.updated_by else None,
                )
            )
        return items
