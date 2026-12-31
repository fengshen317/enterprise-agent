"""标签借用只匹配明确地址，拒绝和页面漂移均不得触发替代导航。"""

from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.agents.browser_agent import BrowserAgent
from app.core.errors import ApplicationError
from app.services import browserskill
from app.services import browserskill_tabs as tabs
from app.services import browserskill_tasks as tasks

URL = "https://orders.test/list?line=2#/detail"
TAB = {"scope": "user", "window_id": 11, "tab_id": 7, "url": URL}
START = {"browser_instance_id": "browser", "session_id": "s", "agent_window_id": 20}
BORROW = {"tab_id": 7, "original_window_id": 11, "original_index": 2, "agent_window_id": 20}
RETURN = {"tab_id": 7, "returned_to_window_id": 11, "returned_to_index": 2}


def replies(monkeypatch: pytest.MonkeyPatch, *results: Any) -> AsyncMock:
    """所有命令共用一个有序记录，便于断言未偷偷导航或关闭标签。"""
    send = AsyncMock(side_effect=[r if isinstance(r, Exception) else (r, "") for r in results])
    for module in (tabs, tasks):
        monkeypatch.setattr(module, "invoke", send)
        monkeypatch.setattr(module, "connect", MagicMock())
    return send


def actions(send: AsyncMock) -> list[str]:
    """区分显式归还和会话清理。"""
    return [call.args[2] for call in send.await_args_list]


@pytest.mark.parametrize("drift", [False, True])
async def test_borrow_and_return(monkeypatch: pytest.MonkeyPatch, drift: bool) -> None:
    """命中后不刷新，页面被用户切换时停止读取并归还原标签。"""
    send = replies(monkeypatch, START, {"tabs": [TAB]}, BORROW, RETURN, {})
    state = {"tab_id": 7, "state": {"url": URL + "x" if drift else URL}}
    monkeypatch.setattr(tasks, "observe", AsyncMock(return_value=(state, "body")))
    monkeypatch.setattr(tasks, "settle", AsyncMock(return_value=(state, "body")))
    read = AsyncMock()
    monkeypatch.setattr(tasks, "result_for", read)
    payload = {"operation": "overview", "url": URL}
    if drift:
        with pytest.raises(ApplicationError):
            await tasks.perform(MagicMock(), uuid4(), "browser", payload)
        read.assert_not_awaited()
    else:
        await tasks.perform(MagicMock(), uuid4(), "browser", payload)
        read.assert_awaited_once()
    assert actions(send) == ["start", "list", "borrow", "return", "stop"]
    assert send.await_args_list[1].kwargs["scope"] == "user"
    assert send.await_args_list[3].kwargs == {"session": "s", "tab_id": 7}


async def test_only_navigate_when_no_match(monkeypatch: pytest.MonkeyPatch) -> None:
    """同源不同查询或路由、其他代理的页面均不是目标。"""
    others = [{**TAB, "url": URL.replace("2", "3")}, {**TAB, "url": URL + "s"}, {**TAB, "scope": "agent"}]
    send = replies(monkeypatch, START, {"tabs": others}, {"final_url": URL})
    payload: dict[str, Any] = {"url": URL}
    await tabs.open_target(AsyncMock(), "browser", payload, URL)
    assert actions(send) == ["start", "list", "navigate"]
    assert not payload.get("bsk_borrowed")


async def test_denied_is_not_navigation(monkeypatch: pytest.MonkeyPatch) -> None:
    """拒绝或超时后只清理会话，不能偷偷新开。"""
    send = replies(monkeypatch, START, {"tabs": [TAB]}, ApplicationError("BSK_ACTION_FAILED", "拒绝", 409), {})
    payload: dict[str, Any] = {"url": URL}
    with pytest.raises(ApplicationError, match="借用"):
        await tabs.open_target(AsyncMock(), "browser", payload, URL)
    assert actions(send) == ["start", "list", "borrow", "stop"]
    assert not payload.get("bsk_session")


async def test_duplicate_requires_fresh_choice(monkeypatch: pytest.MonkeyPatch) -> None:
    """只展示精确匹配项，选择后重新核对标签并禁止替换成另一个候选。"""
    listing = {"tabs": [{**TAB, "tab_id": 4}, TAB, {**TAB, "url": "https://private.test/"}]}
    send = replies(monkeypatch, START, listing, {}, START, listing, BORROW)
    payload: dict[str, Any] = {"url": URL}
    with pytest.raises(ApplicationError, match="选择"):
        await tabs.open_target(AsyncMock(), "browser", payload, URL)
    assert len(payload["tab_choices"]) == 2 and "private" not in str(payload)
    payload["bsk_choice"] = list(payload["tab_choices"])[1]
    await tabs.open_target(AsyncMock(), "browser", payload, URL)
    assert actions(send) == ["start", "list", "stop", "start", "list", "borrow"]
    assert send.await_args.kwargs["tab_id"] == 7


async def test_changed_choice_is_not_replaced(monkeypatch: pytest.MonkeyPatch) -> None:
    """只剩另一张同址标签时，不能忽略先前的选择或重新导航。"""
    send = replies(monkeypatch, START, {"tabs": [TAB]}, {})
    data: dict[str, Any] = {"bsk_candidates": {"key": [4, 11]}, "bsk_choice": "key"}
    with pytest.raises(ApplicationError, match="已变化"):
        await tabs.open_target(AsyncMock(), "browser", data, URL)
    assert actions(send) == ["start", "list", "stop"]


@pytest.mark.parametrize("action", ["close", "select", "create", "borrow", "list"])
async def test_forbid_arbitrary_tabs(action: str) -> None:
    """拒绝切换、关闭、覆盖确认策略或扩大列举范围。"""
    client = AsyncMock()
    with pytest.raises(ApplicationError, match="未授权"):
        await browserskill.invoke(client, "tabs", action, session="s", tab_id=7, confirm=False)
    client.call_tool.assert_not_called()


@pytest.mark.parametrize("receipt", [ApplicationError("BSK_ACTION_FAILED", "未确认", 409), {"tab_id": 3}])
async def test_return_must_be_confirmed(monkeypatch: pytest.MonkeyPatch, receipt: Any) -> None:
    """归还失败应停会话兜底，不能展示成功。"""
    send = replies(monkeypatch, receipt, {})
    data = {"bsk_session": "s", "bsk_borrowed": 7}
    await tabs.return_tab(AsyncMock(), data)
    assert actions(send) == ["return", "stop"]
    assert data["tab_status"] == "unconfirmed"


async def test_login_reuses_borrow(monkeypatch: pytest.MonkeyPatch) -> None:
    """登录卡复查不借第二次，同一会话成功后只归还一次。"""
    send = replies(monkeypatch, START, {"tabs": [TAB]}, BORROW, RETURN, {})
    state = {"tab_id": 7, "state": {"url": URL}}
    observe = AsyncMock(side_effect=[(state, '@e1 textbox "密码"'), (state, "正文")])
    monkeypatch.setattr(tasks, "observe", observe)
    monkeypatch.setattr(tasks, "settle", AsyncMock(return_value=(state, "正文")))
    monkeypatch.setattr(tasks, "result_for", AsyncMock())
    data = {"operation": "overview", "url": URL}
    identifier = uuid4()
    with pytest.raises(ApplicationError, match="登录"):
        await tasks.perform(MagicMock(), identifier, "browser", data)
    assert actions(send) == ["start", "list", "borrow"]
    data["blocker"] = "login_required"
    await tasks.perform(MagicMock(), identifier, "browser", data)
    assert actions(send) == ["start", "list", "borrow", "return", "stop"]


async def test_agent_releases_on_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """跨步骤选择动作失败时也要把用户标签还回去。"""
    send = replies(monkeypatch, RETURN, {})
    agent = BrowserAgent(MagicMock(), MagicMock(), MagicMock(), MagicMock())
    agent._active_task = {
        "workflow_id": str(uuid4()), "bsk_borrowed": 7, "bsk_session": "s", "tab_status": "borrowed",
    }
    monkeypatch.setattr(agent, "_read", AsyncMock(side_effect=ApplicationError("BSK_PLAN", "无法选择", 409)))
    with pytest.raises(ApplicationError, match="无法选择"):
        await agent.run(MagicMock())
    assert actions(send) == ["return", "stop"]
