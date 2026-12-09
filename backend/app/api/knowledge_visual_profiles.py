"""系统管理员维护视觉版面解析服务的接口。"""

from typing import cast

from fastapi import APIRouter, Request, Response

from app.api.auth import SystemAdminDependency
from app.schemas.knowledge_visual_profiles import VisualProfileDraft, VisualProfilesView, VisualProfileTest
from app.services.knowledge_visual_profiles import KnowledgeVisualProfiles

router = APIRouter(prefix="/api/admin/knowledge-visual", tags=["知识库视觉解析配置"])


def service(request: Request, response: Response) -> KnowledgeVisualProfiles:
    """为配置响应禁止缓存，并读取应用级服务。"""
    response.headers["Cache-Control"] = "no-store"
    return cast(KnowledgeVisualProfiles, request.app.state.knowledge_visual_profiles)


@router.get("", response_model=VisualProfilesView)
async def get_profile(request: Request, response: Response, identity: SystemAdminDependency) -> VisualProfilesView:
    """读取系统默认视觉解析档案。"""
    return await service(request, response).view()


@router.post("/test", response_model=VisualProfileTest)
async def test_profile(
    body: VisualProfileDraft, request: Request, response: Response, identity: SystemAdminDependency,
) -> VisualProfileTest:
    """检查候选视觉服务是否可用。"""
    return await service(request, response).test(body)


@router.put("", response_model=VisualProfilesView)
async def save_profile(
    body: VisualProfileDraft, request: Request, response: Response, identity: SystemAdminDependency,
) -> VisualProfilesView:
    """验证后保存，后续解析任务读取新档案。"""
    return await service(request, response).save(body, identity.user_id)
