"""系统管理员维护原生知识库嵌入连接的接口。"""

from fastapi import APIRouter, Request, Response

from app.api.auth import SystemAdminDependency
from app.schemas.knowledge_embeddings import EmbeddingConnectionTest, EmbeddingProfileDraft, EmbeddingProfilesView
from app.services.embedding_profiles import EmbeddingProfiles

router = APIRouter(prefix="/api/admin/knowledge-embedding", tags=["知识库嵌入配置"])


def _profiles(request: Request, response: Response) -> EmbeddingProfiles:
    """取得当前进程连接服务，禁止缓存管理结果。"""
    response.headers["Cache-Control"] = "no-store"
    profiles: EmbeddingProfiles = request.app.state.embedding_profiles
    return profiles


@router.get("", response_model=EmbeddingProfilesView)
async def get_embedding_profiles(
    request: Request, response: Response, identity: SystemAdminDependency,
) -> EmbeddingProfilesView:
    """查看新库默认模型和已保存连接。"""
    return await _profiles(request, response).view()


@router.put("", response_model=EmbeddingProfilesView)
async def save_embedding_profile(
    body: EmbeddingProfileDraft, request: Request, response: Response, identity: SystemAdminDependency,
) -> EmbeddingProfilesView:
    """验证并保存连接，用于以后新建的知识库。"""
    return await _profiles(request, response).save(body, identity.user_id)


@router.post("/test", response_model=EmbeddingConnectionTest)
async def test_embedding_profile(
    body: EmbeddingProfileDraft, request: Request, response: Response, identity: SystemAdminDependency,
) -> EmbeddingConnectionTest:
    """发送合成文本并校验向量维度，保留当前默认选择。"""
    return await _profiles(request, response).test(body)
