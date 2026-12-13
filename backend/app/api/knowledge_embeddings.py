"""系统管理员维护原生知识库嵌入连接的接口。"""

import re

from fastapi import APIRouter, Request, Response

from app.api.auth import SystemAdminDependency
from app.api.provider_credentials import provider_key
from app.core.errors import ApplicationError
from app.schemas.knowledge_embeddings import (
    EmbeddingConnectionTest,
    EmbeddingProfileAvailability,
    EmbeddingProfileDraft,
    EmbeddingProfilesView,
)
from app.services.embedding_profiles import EmbeddingProfiles
from app.services.model_discovery import DimensionRequest

router = APIRouter(prefix="/api/admin/knowledge-embedding", tags=["知识库嵌入配置"])


def _profiles(request: Request, response: Response) -> EmbeddingProfiles:
    """取得当前进程连接服务，禁止缓存管理结果。"""
    response.headers["Cache-Control"] = "no-store"
    profiles: EmbeddingProfiles = request.app.state.embedding_profiles
    return profiles


@router.post("/measure")
async def measure_dimensions(
    body: DimensionRequest, request: Request, response: Response, identity: SystemAdminDependency,
    credential_ref: str | None = None,
) -> EmbeddingConnectionTest:
    """无需预填维度即可实测选中模型。"""
    if credential_ref:
        body.api_key = await provider_key(request, credential_ref, body.url, body.api_key)
    return await _profiles(request, response).measure(body.url, body.model, body.api_key)


@router.get("", response_model=EmbeddingProfilesView)
async def get_embedding_profiles(
    request: Request, response: Response, identity: SystemAdminDependency,
) -> EmbeddingProfilesView:
    """查看新库默认模型和已保存连接。"""
    return await _profiles(request, response).view()


@router.put("", response_model=EmbeddingProfilesView)
async def save_embedding_profile(
    body: EmbeddingProfileDraft, request: Request, response: Response, identity: SystemAdminDependency,
    credential_ref: str | None = None,
) -> EmbeddingProfilesView:
    """验证并保存连接，用于以后新建的知识库。"""
    if credential_ref:
        body.api_key = await provider_key(request, credential_ref, body.url, body.api_key)
    return await _profiles(request, response).save(
        body, identity.user_id, check_provider=request.app.state.config_service.check_provider,
    )


@router.post("/test", response_model=EmbeddingConnectionTest)
async def test_embedding_profile(
    body: EmbeddingProfileDraft, request: Request, response: Response, identity: SystemAdminDependency,
) -> EmbeddingConnectionTest:
    """发送合成文本并校验向量维度，保留当前默认选择。"""
    return await _profiles(request, response).test(body)


@router.patch("/{profile_id}/availability", response_model=EmbeddingProfilesView)
async def set_embedding_profile_availability(
    profile_id: str, body: EmbeddingProfileAvailability, request: Request, response: Response,
    identity: SystemAdminDependency,
) -> EmbeddingProfilesView:
    """控制档案能否供新知识库选择，既有库仍按固定模型运行。"""
    if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", profile_id) is None:
        raise ApplicationError("KNOWLEDGE_EMBEDDING_PROFILE_NOT_FOUND", "找不到该向量档案", 404)
    return await _profiles(request, response).set_availability(profile_id, body, identity.user_id)
