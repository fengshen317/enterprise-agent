"""在已绑定设备上借用用户标签。候选列表不进入模型、日志或其他工作空间。"""

from contextlib import suppress
from typing import Any
from uuid import UUID, uuid4

from mcp import ClientSession

from app.core.config import Settings
from app.core.errors import ApplicationError
from app.services.browserskill import BORROW_SECONDS, connect, invoke, unavailable
from app.services.browserskill_page import verify_page


def _matches(listing: dict[str, Any], url: str) -> list[dict[str, Any]]:
    """忽略扩展页和无效地址，按完整路径、参数和片段匹配，不按站点猜测。"""
    from app.services.browser_tasks import _tab_key

    key = _tab_key(url)
    matches = []
    if not isinstance(listing.get("tabs"), list):
        raise unavailable()
    for tab in listing["tabs"]:
        if (not isinstance(tab, dict) or tab.get("scope") != "user" or type(tab.get("tab_id")) is not int
                or type(tab.get("window_id")) is not int or not isinstance(tab.get("url"), str)):
            continue
        with suppress(ApplicationError):
            if _tab_key(tab["url"]) == key:
                matches.append(tab)
    return matches


def _choose(data: dict[str, Any], matches: list[dict[str, Any]]) -> dict[str, Any] | None:
    """卡片只能提交上次发出的随机选项，重新列举后还要匹配原标签及窗口。"""
    choice = data.pop("bsk_choice", None)
    candidates = data.pop("bsk_candidates", {})
    data.pop("tab_choices", None)
    if choice:
        for tab in matches:
            if [tab["tab_id"], tab["window_id"]] == candidates.get(choice):
                return tab
        raise ApplicationError("BSK_STALE", "所选标签页已变化，请重新检查。", 409)
    if len(matches) <= 1:
        return matches[0] if matches else None
    choices = {}
    bindings = {}
    windows: dict[int, int] = {}
    for index, tab in enumerate(matches, 1):
        token = uuid4().hex
        window = windows.setdefault(tab["window_id"], len(windows) + 1)
        label = str(tab.get("title") or "无标题").strip()[:60]
        choices[token] = f"{index}. 窗口 {window} · {label}" + ("（窗口内已选中）" if tab.get("active") else "")
        bindings[token] = [tab["tab_id"], tab["window_id"]]
    data.update(tab_choices=choices, bsk_candidates=bindings)
    raise ApplicationError("BSK_CHOOSE_TAB", "有多个相同网址，请选择要借用的标签页。", 409)


async def open_target(client: ClientSession, binding: str, data: dict[str, Any], url: str) -> str:
    """首次优先借用，只有确认没有匹配时才可在代理窗口导航。"""
    started, _ = await invoke(client, "session", "start", browser=binding, focus=False)
    sid: str = started["session_id"]
    data["bsk_session"] = sid
    ready = False
    try:
        if started["browser_instance_id"] != binding:
            raise unavailable()
        listing, _ = await invoke(client, "tabs", "list", session=sid, scope="user")
        tab = _choose(data, _matches(listing, url))
        if tab is None:
            nav, _ = await invoke(client, "page", "navigate", session=sid, url=url)
            verify_page(nav["final_url"], url)
        else:
            try:
                borrowed, _ = await invoke(
                    client, "tabs", "borrow", session=sid, tab_id=tab["tab_id"],
                    confirmation_timeout_ms=BORROW_SECONDS * 1000,
                )
            except ApplicationError as error:
                raise ApplicationError(
                    "BSK_BORROW", "借用未获确认，可能已拒绝、超时或页面已变化。请检查浏览器提示后再试。", 409,
                ) from error
            if (borrowed.get("tab_id") != tab["tab_id"] or borrowed.get("original_window_id") != tab["window_id"]
                    or borrowed.get("agent_window_id") != started["agent_window_id"]):
                raise ApplicationError("BSK_STALE", "借用期间标签页或窗口已变化，已停止读取。", 409)
            data.update(bsk_tab=tab["tab_id"], bsk_borrowed=tab["tab_id"], tab_status="borrowed")
        ready = True
        return sid
    finally:
        if not ready:
            # 不确定是否已移动时由原生会话清理归还，不重复借用。
            with suppress(ApplicationError):
                await invoke(client, "session", "stop", session=sid)
            data.pop("bsk_session", None)


async def return_tab(client: ClientSession, data: dict[str, Any]) -> None:
    """归还指定标签后关闭代理会话，归还异常时让原生 stop 兜底，不声称已经归还。"""
    sid, tab = data["bsk_session"], data["bsk_borrowed"]
    data["tab_status"] = "unconfirmed"
    try:
        receipt, _ = await invoke(client, "tabs", "return", session=sid, tab_id=tab)
        if receipt.get("tab_id") == tab and type(receipt.get("returned_to_window_id")) is int:
            data["tab_status"] = "fallback" if receipt.get("fallback") else "returned"
    except (ApplicationError, ValueError, TypeError, KeyError):
        # 即使缺少回执也要保留已读取的数据，并明确提示用户核对。
        data["tab_status"] = "unconfirmed"
    finally:
        with suppress(ApplicationError):
            await invoke(client, "session", "stop", session=sid)


async def release_borrowed(settings: Settings, workflow: UUID, data: dict[str, Any]) -> None:
    """任务跨 MCP 连接执行或异常退出时，仅按原作用域释放，绝不新开会话。"""
    if not data.get("bsk_borrowed") or data.get("tab_status") != "borrowed":
        return
    try:
        async with connect(settings, workflow) as client:
            await return_tab(client, data)
    except (ApplicationError, ValueError, KeyError, TypeError):
        data["tab_status"] = "unconfirmed"
