"""序列的浏览器试点接口，包括设备配对与受控远程接管。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request, Response

from app.api.auth import ScopeDependency
from app.schemas.browser import (
    BrowserAvailability,
    BrowserClaim,
    BrowserCloudStart,
    BrowserCloudView,
    BrowserDeviceReceipt,
    BrowserInput,
    BrowserPairingView,
    BrowserResult,
    BrowserSnapshot,
)
from app.services.browser_read import BrowserReadService

router = APIRouter(prefix="/api/browser", tags=["浏览器只读试点"])
NO_STORE = {"Cache-Control": "no-store"}


def service(request: Request, response: Response) -> BrowserReadService:
    """读取当前应用的浏览器服务并禁止缓存敏感响应。"""
    response.headers.update(NO_STORE)
    result: BrowserReadService = request.app.state.browser_read_service
    return result


@router.get("")
async def availability(request: Request, response: Response, scope: ScopeDependency) -> BrowserAvailability:
    """当前成员检查试点模式是否已配置。"""
    return service(request, response).availability()


@router.post("/pairing")
async def pairing(request: Request, response: Response, scope: ScopeDependency) -> BrowserPairingView:
    """当前成员为自己的设备生成一次性配对码。"""
    return await service(request, response).create_pairing(scope)


@router.post("/pairing/claim")
async def claim(body: BrowserClaim, request: Request, response: Response) -> BrowserDeviceReceipt:
    """扩展使用配对码领取不具有其他序列 API 权限的设备令牌。"""
    return await service(request, response).claim_pairing(body)


@router.post("/local/snapshot")
async def snapshot(
    body: BrowserSnapshot, request: Request, response: Response,
    authorization: Annotated[str, Header(max_length=96)] = "",
) -> BrowserResult:
    """扩展上传当前标签页显式授权的字段。"""
    prefix, _, token = authorization.partition(" ")
    return await service(request, response).save_local(token if prefix.lower() == "bearer" else "", body)


@router.get("/local")
async def local(request: Request, response: Response, scope: ScopeDependency) -> list[BrowserResult]:
    """查询自己在当前空间的本地读取结果。"""
    return await service(request, response).local_results(scope)


@router.get("/cloud")
async def cloud_list(request: Request, response: Response, scope: ScopeDependency) -> list[BrowserCloudView]:
    """从重载后的当前空间恢复仍有效的云浏览器列表。"""
    return await service(request, response).cloud_sessions(scope)


@router.post("/cloud")
async def start_cloud(
    body: BrowserCloudStart, request: Request, response: Response, scope: ScopeDependency
) -> BrowserCloudView:
    """在已批准的试点站点打开隔离浏览器。"""
    return await service(request, response).start_cloud(scope, body)


@router.delete("/cloud/logins", status_code=204)
async def revoke_login(
    request: Request, response: Response, scope: ScopeDependency,
    account: Annotated[str, Query(min_length=1, max_length=128)],
) -> Response:
    """撤销本用户保存的站点登录状态。"""
    await service(request, response).revoke_login(scope, account)
    return Response(status_code=204, headers=NO_STORE)


@router.get("/cloud/{session_id}")
async def cloud_view(
    session_id: UUID, request: Request, response: Response, scope: ScopeDependency
) -> BrowserCloudView:
    """查询所属云浏览器的状态。"""
    return await service(request, response).cloud_view(scope, session_id)


@router.get("/cloud/{session_id}/frame")
async def cloud_frame(
    session_id: UUID, request: Request, response: Response, scope: ScopeDependency
) -> Response:
    """将实时画面交给当前已认证的所有者，不写入文件或浏览器缓存。"""
    frame = await service(request, response).frame(scope, session_id)
    return Response(frame, media_type="image/jpeg", headers=NO_STORE)


@router.post("/cloud/{session_id}/input")
async def cloud_input(
    session_id: UUID, body: BrowserInput, request: Request, response: Response, scope: ScopeDependency
) -> BrowserCloudView:
    """仅供当前用户在远程画面里手动输入。"""
    return await service(request, response).cloud_input(scope, session_id, body)


@router.post("/cloud/{session_id}/read")
async def cloud_read(
    session_id: UUID, request: Request, response: Response, scope: ScopeDependency
) -> BrowserResult:
    """在接管登录完成后核对来源，并读取用户指定的字段。"""
    return await service(request, response).read_cloud(scope, session_id)


@router.delete("/cloud/{session_id}", status_code=204)
async def close_cloud(
    session_id: UUID, request: Request, response: Response, scope: ScopeDependency
) -> Response:
    """结束本账号当前云浏览器会话。"""
    await service(request, response).close_cloud(scope, session_id)
    return Response(status_code=204, headers=NO_STORE)
