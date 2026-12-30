"""为已配对的本机任务执行一步 BrowserSkill 操作，不用模型参数选择设备。"""

import re
from contextlib import suppress
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApplicationError
from app.models.browser import BrowserRecord
from app.models.identity import User
from app.schemas.auth import ResourceScope
from app.schemas.browser_task import BrowserPageAction, BrowserTaskResult, BrowserTaskView
from app.services.browser_read import BrowserReadService, _now, _owned
from app.services.browserskill import connect, invoke, unavailable
from app.services.browserskill_page import (
    confirmation,
    interact,
    observe,
    page_signals,
    pagination,
    result_for,
    settle,
    verify_page,
)


async def device_for(db: AsyncSession, scope: ResourceScope, device_id: str = "") -> BrowserRecord | None:
    """首次选最近配对设备，后续严格沿用该绑定；账号会话失效后要求重新配对。"""
    query = _owned(scope, "bsk_device").join(User, User.id == BrowserRecord.user_id).where(
        BrowserRecord.payload["session_version"].as_integer() == User.session_version,
    )
    if device_id:
        query = query.where(BrowserRecord.id == UUID(device_id))
    device: BrowserRecord | None = await db.scalar(query.order_by(BrowserRecord.created_at.desc()).limit(1))
    return device


def routing(device: BrowserRecord, action: BrowserPageAction | None, confirmed: bool) -> dict[str, Any]:
    """即使用户重载卡片，也以已保存的业务动作作为确认对象。"""
    return {
        "browserskill": True, "bsk_device": str(device.id),
        "confirm_action": confirmation(action) if confirmed else "打开并读取上方网址",
    }


async def perform(
    browser: BrowserReadService, task_id: UUID, binding: str, payload: dict[str, Any],
) -> BrowserTaskResult:
    """在固定设备上执行单步，绝不通过新会话重放失败动作。"""
    workflow = UUID(payload["workflow_id"]) if payload.get("workflow_id") else task_id
    url = payload["url"]
    if payload.get("agent_phase") and payload.get("verified_destination"):
        # 入口仍绑定原消息，只有同一工作流已观察到的同源页面可接续查询。
        verify_page(payload["verified_destination"], url)
        url = payload["verified_destination"]
    action = BrowserPageAction.model_validate(payload["action"]) if payload.get("action") else None
    async with connect(browser.settings, workflow) as client:
        sid = payload.get("bsk_session")
        if not sid:
            if action:
                raise unavailable()
            started, _ = await invoke(client, "session", "start", browser=binding, focus=False)
            if started["browser_instance_id"] != binding:
                raise unavailable()
            sid = payload["bsk_session"] = started["session_id"]
            nav, _ = await invoke(client, "page", "navigate", session=sid, url=url)
            verify_page(nav["final_url"], url)
        state, vom = await observe(client, sid, url)
        if re.search(r'(?i)password|密码|扫码登录|请先登录', vom) or re.search(
            r"/(login|signin|sign-in)(?:[/?#]|$)", state["state"]["url"], re.I
        ):
            raise ApplicationError("BSK_LOGIN", "请在 BrowserSkill 任务窗口完成登录后继续。", 409)
        before = ""
        expected_page = None
        if action:
            if state["context_id"] != payload.get("bsk_context") or state["tab_id"] != payload.get("bsk_tab"):
                raise ApplicationError("BSK_STALE", "页面已切换，未执行动作，请重新观察。", 409)
            if payload.get("agent_phase"):
                from app.services.browser_tasks import _tab_key

                if _tab_key(state["state"]["url"]) != _tab_key(url):
                    raise ApplicationError("BSK_STALE", "已离开授权的查询页。", 409)
                if page_signals(vom) != payload.get("page_signals"):
                    # 动画中的临时帧不代表授权变化，但必须恢复原有回显与控件引用才能继续。
                    state, vom = await settle(client, sid, url)
                    if (state["context_id"] != payload.get("bsk_context") or state["tab_id"] != payload.get("bsk_tab")
                            or _tab_key(state["state"]["url"]) != _tab_key(url)
                            or page_signals(vom) != payload.get("page_signals")):
                        raise ApplicationError("BSK_STALE", "筛选条件已变化，未执行动作。", 409)
                    payload["recovery"] = "重新核对原筛选条件"
            jump = payload.get("agent_phase") == "jump"
            if jump and action.value:
                expected_page = int(action.value)
            elif payload.get("agent_phase") == "page" and (pager := pagination(vom)):
                expected_page = pager["number"] + 1
            if jump or payload.get("agent_phase") in {"dropdown", "option"} or (
                action.kind == "click" and not confirmation(action)
            ):
                before = vom
            payload["bsk_sent"] = True
            try:
                await interact(client, sid, state, vom, action, jump=jump)
            except ApplicationError as error:
                if error.code == "BSK_STALE":
                    payload["bsk_sent"] = False
                if expected_page is None or error.code not in {"BSK_ACTION_FAILED", "BSK_UNCONFIRMED"}:
                    raise error
                payload["recovery"] = "分页回执异常，重新核对页码"
        phase = payload.get("agent_phase")
        selection = action.label.partition(" ")[2].partition(" · ")[0] if action and phase == "option" else ""
        previous_total = pagination(before).get("total") if phase in {"query", "locate"} else None

        async def wait_for_result() -> tuple[dict[str, Any], str]:
            """回执丢失后重新观察也必须满足原条件，不放宽页码、选项或初始控件要求。"""
            return await settle(
                client, sid, url, before, initial_query=phase == "observe", expected_page=expected_page,
                dropdown=phase == "dropdown", selection=selection, previous_total=previous_total,
            )

        try:
            state, vom = await wait_for_result()
        except ApplicationError as error:
            if not payload.get("agent_phase") or error.code not in {"BSK_BUSY", "BSK_UNCONFIRMED"}:
                raise
            # 组件可能延迟刷新，第二次只观察同一标签，不重放首次动作。
            payload["recovery"] = "等待后重新观察"
            state, vom = await wait_for_result()
        if expected_page is not None and pagination(vom).get("number") != expected_page:
            payload["recovery"] = "重新观察分页结果"
            state, vom = await wait_for_result()
            if pagination(vom).get("number") != expected_page:
                raise ApplicationError("BSK_PAGE", "重新观察仍未到目标页，未重复发送动作。", 409)
        if (action or payload.get("verified_destination")) and payload.get("agent_phase") and (
            state["context_id"] != payload.get("bsk_context") or state["tab_id"] != payload.get("bsk_tab")
        ):
            raise ApplicationError("BSK_STALE", "动作后页面上下文已变化，停止合并。", 409)
        if payload["operation"] != "workflow" or payload.get("agent_phase"):
            from app.services.browser_tasks import _tab_key

            if _tab_key(state["state"]["url"]) != _tab_key(url):
                raise ApplicationError("BSK_NAVIGATION", "浏览器已离开指定页面，请检查网址。", 409)
        result = await result_for(client, sid, payload, state, vom)
        if payload["operation"] == "workflow":
            payload.update(bsk_context=state["context_id"], bsk_tab=state["tab_id"])
        else:
            with suppress(ApplicationError):
                await invoke(client, "session", "stop", session=sid)
        return result


async def execute(
    browser: BrowserReadService, scope: ResourceScope, task_id: UUID, confirmed: bool,
) -> BrowserTaskView:
    """先提交领取标记，再执行外部动作。并发请求、浏览器刷新或进程重启不能重复派发。"""
    from app.services.browser_tasks import BrowserTaskService

    tasks = BrowserTaskService(browser)
    if not browser.settings.browserskill_enabled or not browser.availability().local_enabled:
        raise unavailable()
    async with browser.factory.begin() as db:
        record = await tasks._get(db, scope, task_id, active=True, lock=True)
        payload = dict(record.payload)
        if not payload.get("browserskill") or payload["mode"] != "local":
            raise unavailable()
        if payload["status"] != "waiting_device" or payload.get("dispatched"):
            return tasks._view(record)
        if payload.get("confirm_action") and not confirmed:
            raise ApplicationError("BSK_CONFIRM", "请先确认本次操作。", 409)
        device = await device_for(db, scope, payload["bsk_device"])
        if not device:
            raise unavailable()
        binding = device.payload["browser_id"]
        record.payload = {**payload, "dispatched": True, "message": "BrowserSkill 正在执行，请勿重复操作。"}
    try:
        result = await perform(browser, task_id, binding, payload)
    except (ApplicationError, ValueError, KeyError, TypeError) as error:
        issue = error if isinstance(error, ApplicationError) else unavailable()
        payload.update(
            dispatched=bool(payload.get("bsk_sent")),
            blocker="login_required" if issue.code == "BSK_LOGIN" else "page_unavailable",
            message=issue.message if not payload.get("bsk_sent") else "操作结果未确认，请人工核对，系统不会重放。",
        )
    else:
        payload.update(
            status="completed", result=result.model_dump(mode="json"), completed_at=_now().isoformat(),
            message="", blocker=None, confirm_action="", dispatched=False,
        )
    async with browser.factory.begin() as db:
        record = await tasks._get(db, scope, task_id, active=True, lock=True)
        if not await device_for(db, scope, payload["bsk_device"]):
            raise unavailable()
        if record.payload.get("dispatched") and record.payload["status"] == "waiting_device":
            record.payload = payload
        return tasks._view(record)
