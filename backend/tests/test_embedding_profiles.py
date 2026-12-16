"""验证嵌入档案与当前默认的独立生命周期。"""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api import admin, auth
from app.core.config import Settings
from app.core.errors import ApplicationError
from app.core.secret_files import cipher_for
from app.models.base import Base
from app.models.config import IntegrationConfig
from app.schemas.knowledge_embeddings import EmbeddingProfileDraft
from app.schemas.model_profiles import ModelProfileDraft
from app.services.config_service import ConfigService
from app.services.embedding_profiles import PROBE_TEXT, EmbeddingProfiles
from app.services.model_discovery import CapabilityChange, MediaDraft


@pytest.fixture
async def embedding_factory(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """为默认指针和档案提供可跨连接读取的测试存储。"""
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'profiles.db').as_posix()}")
    async with engine.begin() as connection:
        config_table = Base.metadata.tables[IntegrationConfig.__tablename__]
        await connection.run_sync(Base.metadata.create_all, tables=[config_table])
        # 只建视图统计实际读取的两列，避免 SQLite 编译知识库模型中的 PostgreSQL JSONB 字段。
        await connection.exec_driver_sql(
            "CREATE TABLE knowledge_bases (embedding_model VARCHAR(200), embedding_revision VARCHAR(200))"
        )
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.fixture
def embedding_settings(tmp_path: Path) -> Settings:
    """模拟已有知识库引用的部署基线。"""
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        knowledge_embedding_url="https://deployment.test/v1",
        knowledge_embedding_model="base-model",
        knowledge_embedding_revision="base-revision",
        knowledge_embedding_dimensions=2,
        knowledge_embedding_key=SecretStr("deployment-token"),
        knowledge_embedding_config_key_file=tmp_path / "embedding.key",
    )


def draft(
    url: str = "https://saved.test/v1", model: str = "base-model", revision: str = "saved-revision",
    dimensions: int = 2, api_key: str | None = None, *, clear_key: bool = False,
) -> EmbeddingProfileDraft:
    """构建管理面提交的表单。"""
    return EmbeddingProfileDraft(
        url=url, model=model, revision=revision, dimensions=dimensions,
        api_key=SecretStr(api_key) if api_key is not None else None, clear_key=clear_key,
    )


def valid_response(dimensions: int) -> httpx.Response:
    """返回 OpenAI 兼容格式的非零单条向量。"""
    return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0] * dimensions}]})


async def test_media_credentials(
    embedding_factory: async_sessionmaker[AsyncSession], embedding_settings: Settings, tmp_path: Path,
) -> None:
    """同一视频模型更新原档案，存储和响应均不暴露密钥。"""
    embedding_settings.integration_config_key_file = tmp_path / "media.key"
    cipher_for(embedding_settings.integration_config_key_file, create=True)
    service = ConfigService(embedding_factory, embedding_settings)
    for token in ("first-private", "second-private"):
        draft_media = MediaDraft(url="https://media.test/v1", api_key=SecretStr(token), model="video-1", kind="视频")
        await service.save_media(draft_media, uuid4())
    admin = await service.capabilities(admin=True)
    source = admin.options[0].credential_ref
    assert source and (await service.provider_key(source, draft_media.url)).get_secret_value() == "second-private"
    with pytest.raises(ApplicationError):
        await service.provider_key(source, "https://other.test/v1")
    rows = await service.media_models()
    assert len(rows) == 1 and rows[0].has_key and "private" not in rows[0].model_dump_json()
    async with embedding_factory() as session:
        assert "private" not in (await session.scalars(select(IntegrationConfig.value))).one()


async def test_measure_without_expected_dimensions(
    embedding_factory: async_sessionmaker[AsyncSession], embedding_settings: Settings,
) -> None:
    """未知维度时只对指定服务发送固定样本。"""
    def respond(request: httpx.Request) -> httpx.Response:
        """确保探测不发送部署密钥。"""
        assert request.headers["Authorization"] == "Bearer temporary"
        assert json.loads(request.content) == {"model": "new-model", "input": [PROBE_TEXT]}
        return valid_response(768)

    profiles = EmbeddingProfiles(embedding_factory, embedding_settings, transport=httpx.MockTransport(respond))
    result = await profiles.measure("https://new.test/v1", "new-model", SecretStr("temporary"))
    assert result.ok and result.actual_dimensions == 768
    assert (await profiles.view()).active.source == "deployment"


async def test_model_selection_preserves_existing_connections(
    embedding_factory: async_sessionmaker[AsyncSession], embedding_settings: Settings,
) -> None:
    """验证默认切换后，已有库仍按原修订解析端点与维度。"""
    calls: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        """记录探针收到的凭据与合成输入。"""
        calls.append(request)
        assert json.loads(request.content) == {"model": "base-model", "input": [PROBE_TEXT]}
        return valid_response(3 if request.url.host == "saved.test" else 2)

    transport = httpx.MockTransport(respond)
    profiles = EmbeddingProfiles(embedding_factory, embedding_settings, transport=transport)
    before = await profiles.view()
    assert before.active.source == "deployment"
    assert before.active.has_key
    user_id = uuid4()
    wrong_baseline = draft(revision="base-revision", url="https://other.test/v1")
    with pytest.raises(ApplicationError, match="新的修订号"):
        await profiles.save(wrong_baseline, user_id)
    assert calls == []
    saved = await profiles.save(draft(dimensions=3, api_key="new-private-token"), user_id)
    assert saved.active.id
    assert (await profiles.provider_key(saved.active.id, saved.active.url)).get_secret_value() == "new-private-token"
    with pytest.raises(ApplicationError):
        await profiles.provider_key(saved.active.id, "https://other.test/v1")
    assert saved.active.model_dump(exclude={"id"}) == {
        "url": "https://saved.test/v1", "model": "base-model", "revision": "saved-revision",
        "dimensions": 3, "has_key": True, "source": "saved", "available_to_members": True, "reference_count": 0,
    }
    assert len(saved.profiles) == 2
    assert "new-private-token" not in saved.model_dump_json()
    assert calls[-1].headers["Authorization"] == "Bearer new-private-token"
    async with embedding_factory() as session:
        values = (await session.scalars(select(IntegrationConfig.value))).all()
        assert all("new-private-token" not in value and "deployment-token" not in value for value in values)

    worker = EmbeddingProfiles(embedding_factory, embedding_settings)
    old = await worker.resolve("base-model", "base-revision")
    current = await worker.active()
    assert (old.url, old.dimensions, old.api_key.get_secret_value()) == (
        "https://deployment.test/v1", 2, "deployment-token",
    )
    assert (current.url, current.dimensions, current.api_key.get_secret_value()) == (
        "https://saved.test/v1", 3, "new-private-token",
    )
    with pytest.raises(ApplicationError, match="绑定的嵌入模型配置不可用"):
        await worker.resolve("base-model", "unregistered-revision")

    await profiles.save(draft(url=old.url, revision=old.revision), user_id)
    assert calls[-1].headers["Authorization"] == "Bearer deployment-token"
    assert (await worker.active()).revision == "base-revision"
    assert await worker.resolve("base-model", "saved-revision") == current

    await profiles.save(draft(dimensions=3), user_id)
    assert calls[-1].headers["Authorization"] == "Bearer new-private-token"
    await profiles.save(draft(dimensions=3, clear_key=True), user_id)
    assert "Authorization" not in calls[-1].headers
    assert not (await worker.view()).active.has_key


@pytest.mark.parametrize(
    ("status", "payload", "actual"),
    [
        (200, {"data": [{"index": 0, "embedding": [1, 2, 3]}]}, 3),
        (200, {"data": [{"index": 0, "embedding": [0, 0]}]}, 2),
        (200, {"data": [{"index": 0, "embedding": [1, "2"]}]}, 2),
        (200, {"data": [{"index": 1, "embedding": [1, 2]}]}, None),
        (307, {"secret": "upstream-private-message"}, None),
        (401, {"secret": "upstream-private-message"}, None),
    ],
)
async def test_failed_probe_never_saves_or_exposes_response(
    embedding_factory: async_sessionmaker[AsyncSession], embedding_settings: Settings,
    status: int, payload: dict[str, object], actual: int | None,
) -> None:
    """拒绝无效向量与跳转，隐藏嵌入服务原始报错。"""
    calls: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        """重定向目标不应收到探针或凭据。"""
        calls.append(str(request.url))
        return httpx.Response(status, json=payload, headers={"Location": "https://redirect.test/embeddings"})

    profiles = EmbeddingProfiles(embedding_factory, embedding_settings, transport=httpx.MockTransport(respond))
    candidate = draft(api_key="submitted-token")
    failure = await profiles.test(candidate)
    assert not failure.ok
    assert failure.actual_dimensions == actual
    assert failure.latency_ms >= 0
    assert "upstream-private-message" not in failure.message
    assert "submitted-token" not in failure.message
    with pytest.raises(ApplicationError) as error:
        await profiles.save(candidate, uuid4())
    assert error.value.code == "KNOWLEDGE_EMBEDDING_TEST_FAILED"
    assert calls == ["https://saved.test/v1/embeddings"] * 2
    assert (await profiles.active()).revision == "base-revision"
    assert not embedding_settings.knowledge_embedding_config_key_file.exists()


async def test_lost_key_does_not_replace_ciphertext(
    embedding_factory: async_sessionmaker[AsyncSession], embedding_settings: Settings,
) -> None:
    """缺少专用加密密钥时，已有密文仍可识别且禁止重新建密钥。"""
    profiles = EmbeddingProfiles(
        embedding_factory, embedding_settings, transport=httpx.MockTransport(lambda request: valid_response(2))
    )
    user_id = uuid4()
    await profiles.save(draft(api_key="first-token"), user_id)
    embedding_settings.knowledge_embedding_config_key_file.unlink()
    assert (await profiles.view()).active.has_key
    with pytest.raises(ApplicationError) as error:
        await profiles.save(draft(revision="next-revision", api_key="next-token"), user_id)
    assert error.value.code == "KNOWLEDGE_EMBEDDING_KEY_UNAVAILABLE"
    assert not embedding_settings.knowledge_embedding_config_key_file.exists()
    assert (await profiles.view()).active.revision == "saved-revision"


async def test_admin_view_omits_credentials_in_existing_deployment_url(
    embedding_factory: async_sessionmaker[AsyncSession], embedding_settings: Settings,
) -> None:
    """管理页不回显旧部署地址中可能存在的 URL 凭据。"""
    embedding_settings.knowledge_embedding_url = "https://account:private-password@deployment.test/v1"
    profiles = EmbeddingProfiles(embedding_factory, embedding_settings)
    view = await profiles.view()
    assert view.active.url == ""
    assert "private-password" not in view.model_dump_json()


async def test_concurrent_first_write_cannot_replace_embedding_space(
    embedding_factory: async_sessionmaker[AsyncSession], embedding_settings: Settings,
) -> None:
    """两个管理员同时提交相同修订时，只保留其中一个向量空间。"""
    both_waiting = asyncio.Event()
    probes = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        """等两个提交都进入探针后再允许它们竞争保存。"""
        nonlocal probes
        probes += 1
        if probes == 2:
            both_waiting.set()
        await both_waiting.wait()
        return valid_response(3 if request.url.host == "different.test" else 2)

    transport = httpx.MockTransport(respond)
    first = EmbeddingProfiles(embedding_factory, embedding_settings, transport=transport)
    second = EmbeddingProfiles(embedding_factory, embedding_settings, transport=transport)
    results = await asyncio.gather(
        first.save(draft(), uuid4()),
        second.save(draft(url="https://different.test/v1", dimensions=3), uuid4()),
        return_exceptions=True,
    )
    failures = [item for item in results if isinstance(item, ApplicationError)]
    assert len(failures) == 1
    assert failures[0].code == "KNOWLEDGE_EMBEDDING_PROFILE_IMMUTABLE"
    assert len((await first.view()).profiles) == 2


@pytest.mark.parametrize(
    "url",
    [
        "https://user:private@provider.test/v1",
        "https://provider.test/v1?token=private",
        "https://provider.test/v1#fragment",
        "https://provider.test\\@other.test/v1",
        "https://provider.test/v1/embeddings/",
    ],
)
def test_url_rejects_credentials_and_ambiguous_endpoints(url: str) -> None:
    """拒绝在地址中携带凭据或使用完成后的请求路径。"""
    with pytest.raises(ValidationError):
        draft(url=url)


async def test_reuse_embedding_key_for_catalog_and_ocr(
    embedding_factory: async_sessionmaker[AsyncSession], embedding_settings: Settings, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同址目录读取和 OCR 保存沿用加密向量凭据，默认向量档案不变。"""
    user = uuid4()
    embedding_settings.integration_config_key_file = tmp_path / "media.key"
    cipher_for(embedding_settings.integration_config_key_file, create=True)
    config = ConfigService(embedding_factory, embedding_settings)
    profiles = EmbeddingProfiles(
        embedding_factory, embedding_settings, transport=httpx.MockTransport(lambda _: valid_response(2)),
    )
    original = (await profiles.save(draft(api_key="test-only"), user)).active
    app = FastAPI()
    app.include_router(admin.router)
    app.state.embedding_profiles = profiles
    app.state.config_service = config
    app.dependency_overrides[auth.get_system_admin] = lambda: SimpleNamespace(user_id=user)

    async def catalog(url: str, key: str) -> dict[str, dict[str, object]]:
        """确保凭据只交给原服务。"""
        assert url == original.url + "/models" and key in {"test-only", "replacement-key-test"}
        return {"demo-OCR": {}, "demo-VL": {}, "demo-embedding": {}}

    monkeypatch.setattr("app.services.model_discovery.read_catalog", catalog)
    params = {"credential_ref": "embedding:" + original.id}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        preview = "/api/admin/provider-key/preview"
        masked = await client.post(preview, params=params, json={"url": original.url})
        assert masked.json() == {"masked": "••••••••"}
        assert masked.headers["cache-control"] == "no-store"
        with pytest.raises(ApplicationError):
            await client.post(preview, params=params, json={"url": "https://other.test/v1"})
        found = await client.post("/api/admin/model-catalog", params=params, json={"url": original.url})
        assert found.status_code == 200 and "test-only" not in found.text
        assert {item["kind"] for item in found.json()} == {"OCR", "视觉", "向量"}
        saved = await client.put(
            "/api/admin/media-models", params=params, json={"url": original.url, "model": "demo-OCR", "kind": "OCR"},
        )
        assert saved.status_code == 200 and saved.json()["has_key"] and "test-only" not in saved.text
        choice = (await client.get("/api/admin/model-capabilities")).json()["options"][0]
        assert choice["roles"] == ["ocr"]
        result = await client.put("/api/admin/model-capabilities", json={"role": "ocr", "profile": choice["id"]})
        assert result.status_code == 200
        assert (await config.image_connection(choice["id"], "ocr")).api_key.get_secret_value() == "test-only"
        assert (await profiles.view()).active == original
        llm = ModelProfileDraft(
            name="chat", provider="openai_compatible", base_url=original.url, model_id="chat",
            api_key=SecretStr("test-only"),
        )
        profile = await config.add_model_profile(llm, user)
        personal = await config.add_model_profile(llm, user, personal=True)
        await config.activate_model_profile(profile.id, user)
        other = ConfigService(embedding_factory, embedding_settings.model_copy(deep=True))
        await other.load()
        rotated = await client.put(
            "/api/admin/provider-key", json={"url": original.url, "api_key": "replacement-key-test"},
        )
        masked = await client.post(preview, params=params, json={"url": original.url})
        assert masked.json() == {"masked": "repl••••••••test"}
        assert rotated.status_code == 200 and rotated.json()["updated"] == 3
        assert "replacement-key-test" not in rotated.text
        assert (await other.settings_for_user(user)).llm_api_key.get_secret_value() == "replacement-key-test"
        assert (await config.settings_for_user(user, model=personal.id)).llm_api_key.get_secret_value() == "test-only"
        with pytest.raises(ApplicationError):
            await config.add_model_profile(llm, user)
        with pytest.raises(ApplicationError):
            await client.put("/api/admin/provider-key", json={"url": original.url, "api_key": ""})
        assert (await profiles.active()).api_key.get_secret_value() == "replacement-key-test"
        assert (await config.image_connection(choice["id"], "ocr")).api_key.get_secret_value() == "replacement-key-test"
        assert (await profiles.view()).active == original


async def test_worker_image_grants(
    embedding_factory: async_sessionmaker[AsyncSession], embedding_settings: Settings, tmp_path: Path,
) -> None:
    """升级后独立进程只能使用已开放的图像连接，换钥与撤销同时生效。"""
    user = uuid4()
    embedding_settings.integration_config_key_file = tmp_path / "api.key"
    cipher_for(embedding_settings.integration_config_key_file, create=True)
    api = ConfigService(embedding_factory, embedding_settings)
    media = MediaDraft(url="https://vision.test/v1", model="demo", kind="OCR", api_key=SecretStr("old-secret"))
    await api.save_media(media, user)
    identifier = (await api.capabilities(admin=True)).options[0].id
    await api.change_capability(CapabilityChange(role="ocr", profile=identifier), user)
    embedding_settings.knowledge_native_enabled = True
    worker_settings = embedding_settings.model_copy(update={"integration_config_key_file": tmp_path / "absent"})
    worker = ConfigService(embedding_factory, worker_settings)
    await api.load()
    assert (await worker.image_connection(identifier, "ocr")).api_key.get_secret_value() == "old-secret"
    with pytest.raises(ApplicationError):
        await worker.image_connection(identifier, "vision")
    await api.save_media(media.model_copy(update={"api_key": SecretStr("new-secret")}), user)
    assert (await worker.image_connection(identifier, "ocr")).api_key.get_secret_value() == "new-secret"
    await api.change_capability(CapabilityChange(role="ocr", profile=None), user)
    with pytest.raises(ApplicationError):
        await worker.image_connection(identifier, "ocr")
    assert not worker_settings.integration_config_key_file.exists()

    profile = await api.add_model_profile(ModelProfileDraft(
        name="shared", provider="openai_compatible", base_url=media.url, model_id="chat",
        vision_model_id="vision", api_key=SecretStr("new-secret"),
    ), user)
    await api.set_model_availability(profile.id, True, user)
    assert (await worker.image_connection(profile.id.hex, "vision")).model == "vision"
    await api.rotate_provider_key(
        EmbeddingProfiles(embedding_factory, embedding_settings), media.url, SecretStr("rotated"), user, create=False,
    )
    assert (await worker.image_connection(profile.id.hex, "multimodal")).api_key.get_secret_value() == "rotated"
    await api.set_model_availability(profile.id, False, user)
    with pytest.raises(ApplicationError):
        await worker.image_connection(profile.id.hex, "vision")


async def test_shared_image_roles(
    embedding_factory: async_sessionmaker[AsyncSession], embedding_settings: Settings, tmp_path: Path,
) -> None:
    """仅开放多模态默认时也能作为视觉使用，撤销后智能模式保留正文。"""
    from io import BytesIO
    from unittest.mock import Mock
    from zipfile import ZipFile

    from app.services.image_understanding import ImagePolicy
    from app.services.knowledge_native import NativeKnowledge

    user = uuid4()
    embedding_settings.integration_config_key_file = tmp_path / "api.key"
    cipher_for(embedding_settings.integration_config_key_file, create=True)
    embedding_settings.knowledge_native_enabled = True
    api = ConfigService(embedding_factory, embedding_settings)
    media = MediaDraft(url="https://vision.test/v1", model="demo", kind="多模态", api_key=SecretStr("old-secret"))
    await api.save_media(media, user)
    identifier = (await api.capabilities(admin=True)).options[0].id
    await api.change_capability(CapabilityChange(role="multimodal", profile=identifier), user)
    assert (await api.image_connection(identifier, "vision")).model == "demo"
    assert (await api.image_connection(identifier, "ocr")).model == "demo"
    assert (await api.capabilities()).defaults["vision"] == identifier
    await api.change_capability(CapabilityChange(role="multimodal", profile=None), user)
    with pytest.raises(ApplicationError):
        await api.image_connection(identifier, "vision")
    with pytest.raises(ApplicationError):
        await api.image_connection(identifier, "ocr")
    native = NativeKnowledge(embedding_factory, embedding_settings, Mock(), Mock())
    policy = ImagePolicy(mode="smart", vision=identifier)
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body><w:p><w:r><w:t>sample text</w:t></w:r></w:p></w:body></w:document>'
        ))
    embedding_settings.knowledge_tesseract_command = "tesseract"
    chunks = await native.parse_content(data.getvalue(), "sample.docx", 512, 64, True, 1500, None, policy)
    assert "sample text" in chunks[0].text
    position = chunks[0].positions[0]
    assert isinstance(position, dict) and "授权" in position["visual_warning"]
    with pytest.raises(ApplicationError):
        await native.parse_content(data.getvalue(), "sample.docx", 512, 64, True, 1500, None, ImagePolicy(
            mode="deep", vision=identifier,
        ))
