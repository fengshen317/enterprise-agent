"""持久化知识库嵌入连接，保持模型及修订与现有向量索引的对应关系。"""

import asyncio
import hashlib
import json
import math
from base64 import urlsafe_b64encode
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic
from uuid import UUID

import httpx
from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr, ValidationError
from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import ApplicationError
from app.core.secret_files import cipher_for
from app.models.config import IntegrationConfig
from app.schemas.knowledge_embeddings import (
    EmbeddingConnectionTest,
    EmbeddingProfileDraft,
    EmbeddingProfileFields,
    EmbeddingProfilesView,
    EmbeddingProfileView,
)

PROFILE_PREFIX = "embedding-profile:"
ACTIVE_KEY = "embedding-active-profile"
PROBE_TIMEOUT_SECONDS = 15.0
PROBE_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
PROBE_RESPONSE_CHUNK_BYTES = 64 * 1024
PROBE_TEXT = "Knowledge embedding connection test."


@dataclass(frozen=True, slots=True)
class EmbeddingConnection:
    """构建和检索向量时使用的内存连接。"""

    url: str
    model: str
    revision: str
    dimensions: int
    api_key: SecretStr


class _StoredProfile(EmbeddingProfileFields):
    """用专用密钥保护凭据，公开字段可独立读取。"""

    key_ciphertext: str | None

    def view(self) -> EmbeddingProfileView:
        """返回可公开的档案并省略密文。"""
        return EmbeddingProfileView(
            url=self.url, model=self.model, revision=self.revision, dimensions=self.dimensions,
            has_key=self.key_ciphertext is not None, source="saved",
        )


def _profile_key(model: str, revision: str) -> str:
    """将完整标识映射到集成配置主键的长度限制以内。"""
    identity = json.dumps((model, revision), ensure_ascii=False, separators=(",", ":")).encode()
    digest = urlsafe_b64encode(hashlib.sha256(identity).digest()).decode().rstrip("=")
    return f"{PROFILE_PREFIX}{digest}"


def _profile_unavailable() -> ApplicationError:
    """向调用方说明没有找到绑定的模型，而非回退到其他向量空间。"""
    return ApplicationError("KNOWLEDGE_EMBEDDING_PROFILE_UNAVAILABLE", "知识库绑定的嵌入模型配置不可用", 503)


class EmbeddingProfiles:
    """在部署基线之上维护独立档案，由各进程实时读取。"""

    def __init__(
        self,
        factory: async_sessionmaker[AsyncSession],
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """绑定部署基线、专用密钥文件和数据库。"""
        self._factory = factory
        self._key_file = settings.knowledge_embedding_config_key_file
        self._transport = transport
        self._deployment = EmbeddingConnection(
            settings.knowledge_embedding_url.rstrip("/"),
            settings.knowledge_embedding_model,
            settings.knowledge_embedding_revision,
            settings.knowledge_embedding_dimensions,
            settings.knowledge_embedding_key,
        )

    def _matches_deployment(self, model: str, revision: str) -> bool:
        """仅用配置齐备且标识完全匹配的部署连接服务历史库。"""
        return bool(self._deployment.url and self._deployment.model) and (
            model, revision
        ) == (self._deployment.model, self._deployment.revision)

    @staticmethod
    def _decode(row: IntegrationConfig) -> _StoredProfile:
        """验证磁盘档案与它所在的数据库标识一致。"""
        try:
            profile = _StoredProfile.model_validate_json(row.value)
        except ValidationError as exc:
            raise _profile_unavailable() from exc
        if _profile_key(profile.model, profile.revision) != row.key:
            raise _profile_unavailable()
        return profile

    async def _cipher(self, create_in: AsyncSession | None = None) -> Fernet:
        """仅在尚未保存嵌入凭据时允许创建专用密钥。"""
        try:
            try:
                return await asyncio.to_thread(cipher_for, self._key_file, create=False)
            except FileNotFoundError as exc:
                if create_in is None:
                    raise FileNotFoundError("嵌入凭据加密密钥缺失") from exc
            existing = await create_in.scalars(
                select(IntegrationConfig).where(IntegrationConfig.key.startswith(PROFILE_PREFIX))
            )
            if any(self._decode(row).key_ciphertext is not None for row in existing):
                raise FileNotFoundError("嵌入凭据加密密钥缺失")
            return await asyncio.to_thread(cipher_for, self._key_file, create=True)
        except (OSError, ValueError) as exc:
            raise ApplicationError(
                "KNOWLEDGE_EMBEDDING_KEY_UNAVAILABLE", "无法读取嵌入模型加密密钥，请检查部署文件", 503
            ) from exc

    async def _secret(self, profile: _StoredProfile) -> SecretStr:
        """按需读取单个模型档案的凭据。"""
        if profile.key_ciphertext is None:
            return SecretStr("")
        try:
            cipher = await self._cipher()
            return SecretStr(cipher.decrypt(profile.key_ciphertext.encode()).decode())
        except (InvalidToken, ValueError) as exc:
            raise ApplicationError(
                "KNOWLEDGE_EMBEDDING_KEY_UNAVAILABLE", "嵌入模型凭据无法解密，请检查部署文件", 503
            ) from exc

    async def _connection(self, row: IntegrationConfig) -> EmbeddingConnection:
        """构造访问指定模型所需的配置。"""
        profile = self._decode(row)
        return EmbeddingConnection(
            profile.url, profile.model, profile.revision, profile.dimensions, await self._secret(profile)
        )

    async def resolve(self, model: str, revision: str) -> EmbeddingConnection:
        """读取知识库固定的模型档案，不使用该库以外的默认选择。"""
        async with self._factory() as session:
            row = await session.get(IntegrationConfig, _profile_key(model, revision))
            if row is not None:
                return await self._connection(row)
        if self._matches_deployment(model, revision):
            return self._deployment
        raise _profile_unavailable()

    async def active(self) -> EmbeddingConnection:
        """读取新建知识库使用的默认连接。"""
        async with self._factory() as session:
            active = await session.get(IntegrationConfig, ACTIVE_KEY)
            if active is None:
                return self._deployment
            row = await session.get(IntegrationConfig, active.value)
            if row is None:
                raise _profile_unavailable()
            return await self._connection(row)

    async def view(self) -> EmbeddingProfilesView:
        """返回最新默认与历史档案，不解密任何凭据。"""
        deployment = self._deployment
        try:
            baseline_url = EmbeddingProfileFields.validate_url(deployment.url)
        except ValueError:
            # 历史部署配置未经表单校验，避免回显地址中的认证信息。
            baseline_url = ""
        baseline = EmbeddingProfileView(
            url=baseline_url, model=deployment.model, revision=deployment.revision, dimensions=deployment.dimensions,
            has_key=bool(deployment.api_key.get_secret_value()), source="deployment",
        )
        async with self._factory() as session:
            rows = await session.scalars(select(IntegrationConfig).where(or_(
                IntegrationConfig.key == ACTIVE_KEY, IntegrationConfig.key.startswith(PROFILE_PREFIX),
            )))
            active_key = None
            profiles: dict[str, EmbeddingProfileView] = {}
            for row in rows:
                if row.key == ACTIVE_KEY:
                    active_key = row.value
                else:
                    profiles[row.key] = self._decode(row).view()
        active = profiles.get(active_key) if active_key is not None else baseline
        if active is None:
            raise _profile_unavailable()
        if baseline.model and baseline.url:
            profiles.setdefault(_profile_key(baseline.model, baseline.revision), baseline)
        return EmbeddingProfilesView(
            active=active, profiles=sorted(profiles.values(), key=lambda profile: (profile.model, profile.revision))
        )

    async def _candidate(
        self, draft: EmbeddingProfileDraft, row: IntegrationConfig | None,
    ) -> EmbeddingConnection:
        """保留原向量空间，仅在同一模型、修订和端点下复用凭据。"""
        saved = self._decode(row) if row is not None else None
        baseline = self._deployment if self._matches_deployment(draft.model, draft.revision) else None
        previous = saved or baseline
        if previous is not None and (draft.url, draft.dimensions) != (previous.url, previous.dimensions):
            raise ApplicationError(
                "KNOWLEDGE_EMBEDDING_PROFILE_IMMUTABLE", "更改嵌入服务地址或维度时请填写新的修订号", 409
            )
        secret = SecretStr("")
        if draft.api_key is not None:
            secret = draft.api_key
        elif not draft.clear_key:
            if saved is not None:
                secret = await self._secret(saved)
            elif baseline is not None:
                secret = baseline.api_key
        return EmbeddingConnection(draft.url, draft.model, draft.revision, draft.dimensions, secret)

    async def _draft_connection(self, draft: EmbeddingProfileDraft) -> EmbeddingConnection:
        """关闭数据库会话后再调用外部嵌入模型。"""
        async with self._factory() as session:
            row = await session.get(IntegrationConfig, _profile_key(draft.model, draft.revision))
            return await self._candidate(draft, row)

    async def test(self, draft: EmbeddingProfileDraft) -> EmbeddingConnectionTest:
        """请求一个合成向量，保留尚未保存的修改。"""
        return await self._probe(await self._draft_connection(draft))

    async def save(self, draft: EmbeddingProfileDraft, user_id: UUID) -> EmbeddingProfilesView:
        """通过探针后提交档案与默认选择，避免并发请求改写已有向量空间。"""
        candidate = await self._draft_connection(draft)
        result = await self._probe(candidate)
        if not result.ok:
            raise ApplicationError("KNOWLEDGE_EMBEDDING_TEST_FAILED", result.message, 422)
        key = _profile_key(candidate.model, candidate.revision)
        async with self._factory.begin() as session:
            # 默认指针也作为数据库锁，覆盖同一标识首次并发创建档案的情况。
            await session.execute(insert(IntegrationConfig).values(
                key=ACTIVE_KEY, value="", updated_by=user_id,
            ).on_conflict_do_nothing(index_elements=[IntegrationConfig.key]))
            active = await session.get(IntegrationConfig, ACTIVE_KEY, with_for_update=True)
            if active is None:
                raise _profile_unavailable()
            row = await session.get(IntegrationConfig, key)
            if await self._candidate(draft, row) != candidate:
                raise ApplicationError(
                    "KNOWLEDGE_EMBEDDING_PROFILE_CHANGED", "嵌入档案已更新，请重新加载并测试", 409
                )
            raw_key = candidate.api_key.get_secret_value()
            ciphertext = (await self._cipher(create_in=session)).encrypt(raw_key.encode()).decode() if raw_key else None
            stored = _StoredProfile(
                url=candidate.url, model=candidate.model, revision=candidate.revision, dimensions=candidate.dimensions,
                key_ciphertext=ciphertext,
            )
            now = datetime.now(UTC)
            value = stored.model_dump_json()
            if row is None:
                session.add(IntegrationConfig(key=key, value=value, updated_by=user_id, updated_at=now))
            else:
                row.value = value
                row.updated_by = user_id
                row.updated_at = now
            active.value = key
            active.updated_by = user_id
            active.updated_at = now
        return await self.view()

    async def _probe(self, connection: EmbeddingConnection) -> EmbeddingConnectionTest:
        """以固定输入探测连通性，限制时间、响应大小和错误内容。"""
        start = monotonic()

        def result(ok: bool, message: str, dimensions: int | None = None) -> EmbeddingConnectionTest:
            """统一记录单次探针耗时。"""
            return EmbeddingConnectionTest(
                ok=ok, actual_dimensions=dimensions, latency_ms=round((monotonic() - start) * 1000), message=message,
            )

        raw_key = connection.api_key.get_secret_value()
        headers = {"Accept-Encoding": "identity"}
        if raw_key:
            headers["Authorization"] = f"Bearer {raw_key}"
        content = bytearray()
        try:
            async with asyncio.timeout(PROBE_TIMEOUT_SECONDS), httpx.AsyncClient(
                timeout=PROBE_TIMEOUT_SECONDS, follow_redirects=False, trust_env=False, transport=self._transport,
            ) as client, client.stream(
                "POST", f"{connection.url}/embeddings", headers=headers,
                json={"model": connection.model, "input": [PROBE_TEXT]},
            ) as response:
                if response.status_code in {401, 403}:
                    return result(False, "嵌入服务拒绝鉴权，请检查 API Key 和访问权限")
                if response.status_code == 404:
                    return result(False, "嵌入接口或模型不存在，请检查地址和模型名称")
                if response.status_code == 429:
                    return result(False, "嵌入服务请求受限，请检查配额或稍后重试")
                if not response.is_success:
                    return result(False, "嵌入服务请求失败，请检查地址和模型配置")
                async for chunk in response.aiter_bytes(chunk_size=PROBE_RESPONSE_CHUNK_BYTES):
                    if len(content) + len(chunk) > PROBE_MAX_RESPONSE_BYTES:
                        return result(False, "嵌入服务响应超出测试限制")
                    content.extend(chunk)
        except (TimeoutError, httpx.TimeoutException):
            return result(False, "嵌入服务连接超时")
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            return result(False, "无法连接嵌入服务，请检查地址和后端网络")

        try:
            payload = json.loads(content)
            items = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
                return result(False, "嵌入服务未返回有效的单条向量")
            index, vector = items[0].get("index"), items[0].get("embedding")
            if type(index) is not int or index != 0 or not isinstance(vector, list):
                return result(False, "嵌入服务未返回有效的单条向量")
            dimensions = len(vector)
            if dimensions != connection.dimensions:
                return result(False, f"期望 {connection.dimensions} 维，服务返回 {dimensions} 维", dimensions)
            if not all(type(value) in {int, float} and math.isfinite(value) for value in vector) or not any(vector):
                return result(False, "嵌入向量必须包含有限数值且不能全为零", dimensions)
        except (ValueError, OverflowError, RecursionError):
            return result(False, "嵌入服务返回的向量数据无效")
        return result(True, "连接成功，向量维度与配置一致", dimensions)
