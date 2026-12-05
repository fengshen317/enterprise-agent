"""部署级知识库模型管理，沿用工作台登录与 CSRF。"""

from fastapi import APIRouter, Request, Response

from app.api.auth import SystemAdminDependency
from app.core.errors import ApplicationError
from app.schemas.ragflow_models import (
    EmbeddingSetup,
    EmbeddingStatus,
    NativeEmbedding,
    RagflowAdminAccess,
    TextModelStatus,
)
from app.services.ragflow_models import RagflowModelService

router = APIRouter(prefix="/api/admin/knowledge-model", tags=["知识库模型管理"])


@router.get("/access", response_model=RagflowAdminAccess)
async def get_ragflow_admin_access(
    request: Request, response: Response, identity: SystemAdminDependency,
) -> RagflowAdminAccess:
    """向系统管理员提供本机入口，保持 RAGFlow 运维端口的回环绑定。"""
    if not request.app.state.settings.knowledge_legacy_enabled:
        raise ApplicationError("RAGFLOW_NOT_CONFIGURED", "旧知识库后台已退役", 404)
    response.headers["Cache-Control"] = "no-store"
    port = request.app.state.settings.ragflow_ui_port
    return RagflowAdminAccess(local_url=f"http://127.0.0.1:{port}/admin", local_port=port)


def model_service(request: Request) -> RagflowModelService | None:
    """获取当前部署的模型服务。"""
    result: RagflowModelService | None = request.app.state.ragflow_model_service
    return result


async def deployed_models(request: Request, status: EmbeddingStatus) -> EmbeddingStatus:
    """补充管理员可读的原生配置和旧引擎开关。"""
    settings = request.app.state.settings
    status.legacy_enabled = settings.knowledge_legacy_enabled
    if settings.knowledge_enabled and settings.knowledge_native_enabled:
        active = (await request.app.state.embedding_profiles.view()).active
        status.native_model = NativeEmbedding(
            name=active.model,
            revision=active.revision,
            dimensions=active.dimensions,
        )
    return status


@router.get("", response_model=EmbeddingStatus)
async def get_embedding_status(
    request: Request, response: Response, identity: SystemAdminDependency
) -> EmbeddingStatus:
    """提供连接状态和当前默认模型信息。"""
    response.headers["Cache-Control"] = "no-store"
    service = model_service(request)
    status = await service.status() if service is not None else EmbeddingStatus(state="not_connected")
    return await deployed_models(request, status)


@router.post("", response_model=EmbeddingStatus)
async def configure_embedding(
    body: EmbeddingSetup, request: Request, response: Response, identity: SystemAdminDependency
) -> EmbeddingStatus:
    """验证并应用候选 Embedding 模型。"""
    response.headers["Cache-Control"] = "no-store"
    service = model_service(request)
    if service is None:
        raise ApplicationError("RAGFLOW_NOT_CONFIGURED", "RAGFlow 服务账号尚未就绪", 503)
    return await deployed_models(request, await service.configure(body))


@router.get("/text", response_model=TextModelStatus)
async def get_text_model_status(
    request: Request, response: Response, identity: SystemAdminDependency,
) -> TextModelStatus:
    """仅允许系统管理员查看解析辅助模型的配置状态。"""
    response.headers["Cache-Control"] = "no-store"
    service = model_service(request)
    return await service.text_status() if service else TextModelStatus(state="not_connected")


@router.post("/text", response_model=TextModelStatus)
async def configure_text_model(
    request: Request, response: Response, identity: SystemAdminDependency,
) -> TextModelStatus:
    """使用现有部署级文本模型配置，不接收浏览器传入的账号或密钥。"""
    response.headers["Cache-Control"] = "no-store"
    service = model_service(request)
    if service is None:
        raise ApplicationError("RAGFLOW_NOT_CONFIGURED", "RAGFlow 服务账号尚未就绪", 503)
    return await service.configure_text(request.app.state.settings)
