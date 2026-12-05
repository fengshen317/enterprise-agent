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
from app.schemas.browser_task import (
    BrowserDeviceCapability,
    BrowserDeviceTarget,
    BrowserDeviceTask,
    BrowserDeviceView,
    BrowserTaskDefer,
    BrowserTaskModeIn,
    BrowserTaskResult,
    BrowserTaskView,
)
from app.services.browser_read import BrowserReadService
from app.services.browser_tasks import BrowserTaskService

router = APIRouter(prefix="/api/browser", tags=["浏览器连接器"])
NO_STORE = {"Cache-Control": "no-store"}
DeviceAuthorization = Annotated[str, Header(max_length=96)]


def service(request: Request, response: Response) -> BrowserReadService:
    """读取当前应用的浏览器服务并禁止缓存敏感响应。"""
    response.headers.update(NO_STORE)
    result: BrowserReadService = request.app.state.browser_read_service
    return result


def _device_token(authorization: str) -> str:
    """浏览器设备接口只接受配对服务签发的短期凭据。"""
    prefix, _, token = authorization.partition(" ")
    return token if prefix.lower() == "bearer" else ""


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
    authorization: DeviceAuthorization = "",
) -> BrowserResult:
    """扩展上传当前标签页显式授权的字段。"""
    return await service(request, response).save_local(_device_token(authorization), body)


@router.get("/devices")
async def devices(request: Request, response: Response, scope: ScopeDependency) -> list[BrowserDeviceView]:
    """提供当前工作空间内的本机扩展配对状态。"""
    return await BrowserTaskService(service(request, response)).devices(scope)


@router.post("/device/status")
async def device_status(
    request: Request, response: Response, authorization: DeviceAuthorization = "",
) -> BrowserDeviceView:
    """扩展查询它自己的设备配对是否仍有效。"""
    return await BrowserTaskService(service(request, response)).device_status(_device_token(authorization))


@router.post("/device/tasks")
async def device_tasks(
    body: BrowserDeviceTarget, request: Request, response: Response, authorization: DeviceAuthorization = "",
) -> list[BrowserDeviceTask]:
    """只向目标标签页交付已选择本机执行的任务。"""
    return await BrowserTaskService(service(request, response)).device_tasks(
        _device_token(authorization), body.url, overview_supported=body.overview_supported,
        workflow_supported=body.workflow_supported,
    )


@router.post("/device/tasks/{task_id}/result")
async def device_result(
    task_id: UUID, body: BrowserTaskResult, request: Request, response: Response,
    authorization: DeviceAuthorization = "",
) -> BrowserTaskView:
    """校验设备上传结果并刷新原对话的任务状态。"""
    tasks = BrowserTaskService(service(request, response))
    return await tasks.save_device_result(_device_token(authorization), task_id, body)


@router.post("/device/tasks/{task_id}/claim")
async def claim_device_task(
    task_id: UUID, request: Request, response: Response, authorization: DeviceAuthorization = "",
    body: BrowserDeviceCapability | None = None,
) -> BrowserDeviceTask:
    """把本机问答任务交给已获用户许可的一次扩展执行。"""
    return await BrowserTaskService(service(request, response)).claim_device_task(
        _device_token(authorization), task_id, overview_supported=body.overview_supported if body else False,
        workflow_supported=body.workflow_supported if body else False,
        resume_login=body.resume_login if body else False,
        bind_url=body.bind_url if body else None,
    )


@router.post("/device/tasks/{task_id}/defer")
async def defer_device_task(
    task_id: UUID, body: BrowserTaskDefer, request: Request, response: Response,
    authorization: DeviceAuthorization = "",
) -> BrowserTaskView:
    """在任务卡提示用户处理登录或核对页面后继续。"""
    return await BrowserTaskService(service(request, response)).defer_device_task(
        _device_token(authorization), task_id, body,
    )


@router.get("/tasks/{task_id}")
async def get_task(
    task_id: UUID, request: Request, response: Response, scope: ScopeDependency,
) -> BrowserTaskView:
    """读取问答中的历史或待处理浏览器任务。"""
    return await BrowserTaskService(service(request, response)).get(scope, task_id)


@router.post("/tasks/{task_id}/mode")
async def task_mode(
    task_id: UUID, body: BrowserTaskModeIn, request: Request, response: Response, scope: ScopeDependency,
) -> BrowserTaskView:
    """把执行端选择绑定到同一个问答任务。"""
    return await BrowserTaskService(service(request, response)).select_mode(scope, task_id, body.mode)


@router.post("/tasks/{task_id}/execute")
async def execute_task(
    task_id: UUID, request: Request, response: Response, scope: ScopeDependency, automatic: bool = False,
) -> BrowserTaskView:
    """从登过录的远端会话继续读取或核对拟填数据。"""
    return await BrowserTaskService(service(request, response)).execute_cloud(scope, task_id, automatic=automatic)


@router.post("/tasks/{task_id}/retry-local")
async def retry_local_task(
    task_id: UUID, request: Request, response: Response, scope: ScopeDependency,
) -> BrowserTaskView:
    """用户完成登录或核对页面后，允许扩展重新领取任务。"""
    return await BrowserTaskService(service(request, response)).retry_device_task(scope, task_id)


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
    frame, login_state = await service(request, response).frame(scope, session_id)
    headers = {**NO_STORE, "X-Sequence-Browser-Login": login_state} if login_state else NO_STORE
    return Response(frame, media_type="image/jpeg", headers=headers)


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
