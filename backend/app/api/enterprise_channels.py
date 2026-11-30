"""飞书、钉钉和 QQ 官方机器人的配置与员工绑定。"""

from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel

from app.api.auth import ScopeDependency, SystemAdminDependency
from app.channels.enterprise import (
    BindCodeView,
    ChannelAppInput,
    ChannelAppView,
    ChannelBindingView,
    EnterpriseChannelService,
)
from app.channels.qq_onboarding import QQOnboarding, QQOnboardingView

router = APIRouter(prefix="/api/channels", tags=["企业渠道"])


class QQOnboardingConfirmation(BaseModel):
    """扫码成功后由系统管理员确定 QQ 机器人使用的环境。"""

    sandbox: bool = False


def qq_onboarding(request: Request) -> QQOnboarding:
    """获取当前 API 实例的 QQ 扫码授权服务。"""
    value: QQOnboarding = request.app.state.qq_onboarding
    return value


def service(request: Request) -> EnterpriseChannelService:
    """获取企业渠道服务。

    Args:
        request: 当前请求。

    Returns:
        应用配置和绑定码服务。
    """
    channel: EnterpriseChannelService = request.app.state.enterprise_channels
    return channel


@router.get("/apps", response_model=list[ChannelAppView])
async def list_apps(request: Request, scope: ScopeDependency) -> list[ChannelAppView]:
    """查看飞书、钉钉、QQ 是否已经配置。不返回密钥。"""
    return await service(request).list_apps(scope)


@router.post("/apps", response_model=ChannelAppView)
async def save_app(
    body: ChannelAppInput, request: Request, identity: SystemAdminDependency, scope: ScopeDependency
) -> ChannelAppView:
    """只有系统管理员可以保存全站共用的机器人，当前空间用于记录操作来源。"""
    return await service(request).save_app(scope, body)


@router.post("/apps/{channel_type}/disable", status_code=204)
async def disable_app(channel_type: str, request: Request, identity: SystemAdminDependency) -> Response:
    """只有系统管理员可以停用全站共用的机器人。"""
    await service(request).disable_app(channel_type)
    return Response(status_code=204)


@router.post("/qq/onboarding", response_model=QQOnboardingView, status_code=201)
async def start_qq_onboarding(
    request: Request, response: Response, identity: SystemAdminDependency,
) -> QQOnboardingView:
    """创建由当前系统管理员会话持有的 QQ 授权二维码。"""
    response.headers["Cache-Control"] = "no-store"
    return await qq_onboarding(request).start(identity.session_id)


@router.get("/qq/onboarding/{authorization_id}", response_model=QQOnboardingView)
async def get_qq_onboarding(
    authorization_id: UUID, request: Request, response: Response, identity: SystemAdminDependency,
) -> QQOnboardingView:
    """读取官方扫码授权状态，密钥留在服务端。"""
    response.headers["Cache-Control"] = "no-store"
    return qq_onboarding(request).status(identity.session_id, authorization_id)


@router.post("/qq/onboarding/{authorization_id}/confirm", response_model=ChannelAppView)
async def confirm_qq_onboarding(
    authorization_id: UUID,
    body: QQOnboardingConfirmation,
    request: Request,
    identity: SystemAdminDependency,
    scope: ScopeDependency,
) -> ChannelAppView:
    """由发起扫码的管理员确认保存全站 QQ 机器人。"""
    return await qq_onboarding(request).finish(identity.session_id, authorization_id, scope, body.sandbox)


@router.delete("/qq/onboarding/{authorization_id}", status_code=204)
async def cancel_qq_onboarding(
    authorization_id: UUID, request: Request, identity: SystemAdminDependency,
) -> Response:
    """取消当前管理员会话发起的扫码授权。"""
    await qq_onboarding(request).cancel(identity.session_id, authorization_id)
    return Response(status_code=204)


@router.post("/{channel_type}/bind-code", response_model=BindCodeView, status_code=201)
async def bind_code(channel_type: str, request: Request, scope: ScopeDependency) -> BindCodeView:
    """为当前用户生成一次性绑定码。"""
    return await service(request).issue_code(scope, channel_type)


@router.get("/{channel_type}/binding", response_model=ChannelBindingView)
async def binding(channel_type: str, request: Request, scope: ScopeDependency) -> ChannelBindingView:
    """查看当前用户在该渠道的绑定。"""
    return await service(request).binding(scope, channel_type)


@router.post("/{channel_type}/unbind", status_code=204)
async def unbind(channel_type: str, request: Request, scope: ScopeDependency) -> Response:
    """解除当前用户的绑定。"""
    await service(request).unbind(scope, channel_type)
    return Response(status_code=204)
