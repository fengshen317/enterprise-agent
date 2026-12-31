"""回归 BrowserSkill 0.7.1 的真实回执形状、授权和数据覆盖检查。"""

from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from mcp import ClientSession
from mcp.types import CallToolResult, TextContent

from app.agents.browser_navigation import check_menu
from app.core.errors import ApplicationError
from app.schemas.browser_task import BrowserPageAction, BrowserPageOverview
from app.services import browserskill_tasks as tasks
from app.services.browserskill import invoke
from app.services.browserskill_page import confirmation, controls, extract, interact, result_for, settle, verify_page

VOM = """@vom 1
    heading "产线"
    @e1 button "查询"
    heading "设备"
    @e2 textbox "物料编码" [empty]
    @e3 combobox "车间" ="全部" [options: "全部"* | p="极板车间"]
    @e4 button "查询"
    @e5 button "下一页"
    @e6 textbox "密码"
    @e7 button "提交审批"
    @e8 Date "日期" ="2026-12-28"
"""
URL = "https://orders.test/detail"
RELEASE = """@vom 1
    @e1 link "Sign in"
    @e2 button "登录"
    @e3 searchbox "Search"
    heading "BrowserSkill Extension 0.7.1"
    StaticText "keep a password hidden after a show-password toggle"
    @e30 link "@author" [ctx: password 密码 扫码登录 请先登录]
    @e31 textbox "请选择密码" [readonly]
    @e32 button "查询"
    @e33 textbox "搜索" ="password" [ctx: Password]
"""


@pytest.mark.parametrize(("path", "controls"), [
    ("/login?next=/detail", ""), ("/#/sign-in", ""),
    ("/", '@e1 textbox "请输入密码" [empty]'),
    ("/", '@e1 textbox [empty] placeholder="Password"'),
    ("/", '@e1 textbox [password]'),
    ("/", '@e1 textbox "Username"\n@e2 button "Sign in"'),
    ("/", 'dialog "扫码登录"'),
])
def test_login_evidence(path: str, controls: str) -> None:
    """登录路由、真实输入框和登录对话框仍要本人处理。"""
    with pytest.raises(ApplicationError, match="登录") as caught:
        check_menu({"tab_id": "t", "state": {"url": "https://orders.test" + path}}, controls, "t")
    assert caught.value.code == "BSK_LOGIN"


async def test_release_is_readable_after_login_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    """旧卡片在原会话复查，正文和链接上下文不能让概览或菜单再次等待登录。"""
    target = URL + "?next=/login"
    state = {"tab_id": "t", "state": {"url": target, "title": "Release"}}
    check_menu(state, RELEASE, "t")
    observe = AsyncMock(return_value=(state, RELEASE))
    send = AsyncMock()
    monkeypatch.setattr(tasks, "connect", MagicMock())
    monkeypatch.setattr(tasks, "observe", observe)
    monkeypatch.setattr(tasks, "invoke", send)
    monkeypatch.setattr("app.services.browserskill_page.observe", observe)
    monkeypatch.setattr("app.services.browserskill_page.discover", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.services.browserskill_page.SETTLE_SECONDS", 0)
    payload = {"operation": "overview", "url": target, "bsk_session": "sid", "blocker": "login_required"}
    result = await tasks.perform(MagicMock(), uuid4(), "device", payload)
    assert isinstance(result, BrowserPageOverview) and "BrowserSkill Extension" in result.text
    assert "password" not in result.text
    assert all(call.args[1] == "sid" for call in observe.await_args_list)
    send.assert_awaited_once()
    assert send.await_args.args[1:] == ("session", "stop")
    assert await settle(AsyncMock(), "sid", target, initial_query=True) == (state, RELEASE)


async def test_login_return_to_original_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """仅在原标签完成登录后才能从同源首页返回指定只读页。"""
    state = {"tab_id": "t", "state": {"url": URL, "title": "Report"}}
    login = (state, '@e1 textbox "密码"')
    home = ({**state, "state": {"url": "https://orders.test/"}}, 'heading "首页"')
    other = ({**home[0], "tab_id": "other"}, home[1])
    observe = AsyncMock(side_effect=[login, login, other, home])
    send = AsyncMock(return_value=({"final_url": URL}, ""))
    monkeypatch.setattr(tasks, "connect", MagicMock())
    monkeypatch.setattr(tasks, "observe", observe)
    monkeypatch.setattr(tasks, "invoke", send)
    monkeypatch.setattr(tasks, "settle", AsyncMock(return_value=(state, RELEASE)))
    monkeypatch.setattr("app.services.browserskill_page.discover", AsyncMock(return_value=[]))
    payload = {"operation": "overview", "url": URL, "bsk_session": "sid"}
    task_id = uuid4()
    for reason in ("密码", "密码", "标签"):
        with pytest.raises(ApplicationError, match=reason):
            await tasks.perform(MagicMock(), task_id, "device", payload)
        payload["blocker"] = "login_required"
        send.assert_not_awaited()
    result = await tasks.perform(MagicMock(), task_id, "device", payload)
    assert result.url == URL
    navigate, stop = send.await_args_list
    assert navigate.args[1:] == ("page", "navigate") and navigate.kwargs == {"session": "sid", "url": URL}
    assert stop.args[1:] == ("session", "stop")


def test_controls_preserve_identity_and_options() -> None:
    """同名控件不能混用，已选项的星号也不能成为下个选项的值。"""
    fields = controls(VOM)
    assert [c.label for c in fields] == [
        "@e1 查询 · 产线", "@e2 物料编码 · 设备", "@e3 车间 · 设备", "@e4 查询 · 设备",
        "@e5 下一页 · 设备", "@e8 日期 · 设备",
    ]
    assert [(o.value, o.label) for o in fields[2].options or []] == [("全部", "全部"), ("p", "极板车间")]
    assert confirmation(BrowserPageAction(kind="filter", label=fields[1].label, value="M123"))
    assert confirmation(BrowserPageAction(kind="click", label="@e1 更改"))
    assert not confirmation(BrowserPageAction(kind="click", label="@e5 下一页"))
    assert not confirmation(BrowserPageAction(kind="click", label=fields[4].label))
    assert confirmation(controls('@e1 button "查询 · 修改"')[0])
    with pytest.raises(ApplicationError, match="跨站"):
        verify_page("https://wrong.test", URL)


async def test_only_overview_accepts_stable_body_with_loading_group(monkeypatch: pytest.MonkeyPatch) -> None:
    """附件区占位仅允许返回截断的正文概览，整页加载或表格读取仍须等待。"""
    text = """@vom 1
    main
      heading "版本更新"
      StaticText "新增扩展图标"
      group
        @e75 button "文件 4"
        StaticText "Loading"
"""
    state = {"state": {"url": URL, "title": "Release"}}
    observe = AsyncMock(return_value=(state, text))
    monkeypatch.setattr("app.services.browserskill_page.observe", observe)
    monkeypatch.setattr("app.services.browserskill_page.discover", AsyncMock(return_value=[]))
    monkeypatch.setattr("app.services.browserskill_page.SETTLE_SECONDS", 0)
    client = AsyncMock(spec=ClientSession)
    assert await settle(client, "sid", URL, overview=True) == (state, text)
    assert observe.await_count >= 4
    result = await result_for(client, "sid", {"operation": "overview"}, state, text)
    assert isinstance(result, BrowserPageOverview) and result.truncated
    assert "新增扩展图标" in result.text and "Loading" not in result.text
    with pytest.raises(ApplicationError, match="仍在变化"):
        await settle(client, "sid", URL)
    for pending in (text + '    StaticText "Loading"', text.replace('StaticText "新增扩展图标"', "")):
        observe.return_value = (state, pending)
        with pytest.raises(ApplicationError, match="仍在变化"):
            await settle(client, "sid", URL, overview=True)


async def test_initial_blank_frames_are_not_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    """单页应用初始空壳即使连续两次相同，也只能等待，不能下发动作。"""
    blank = ({}, "@vom 1")
    page = ({}, VOM.replace('@e6 textbox "密码"', ""))
    login = ({}, VOM)
    observe = AsyncMock(side_effect=[blank, blank, page, page, login, login])
    monkeypatch.setattr("app.services.browserskill_page.observe", observe)
    monkeypatch.setattr("app.services.browserskill_page.SETTLE_SECONDS", 0)
    client = AsyncMock(spec=ClientSession)
    assert await settle(client, "sid", URL, initial_query=True) == page
    assert observe.await_count == 4
    with pytest.raises(ApplicationError, match="登录"):
        await settle(client, "sid", URL, initial_query=True)


async def test_interact_select_and_reject_drift(monkeypatch: pytest.MonkeyPatch) -> None:
    """根据最新帧选择对应值，页面变化后不得按旧引用继续。"""
    send = AsyncMock(return_value=({"selected_values": ["p"]}, ""))
    monkeypatch.setattr("app.services.browserskill_page.invoke", send)
    client = AsyncMock(spec=ClientSession)
    action = BrowserPageAction(kind="filter", label="@e3 车间 · 设备", value="极板车间")
    await interact(client, "s", {"context_id": "c"}, VOM, action)
    assert send.await_args.kwargs["params"] == {"ref": "@e3", "values": ["p"]}
    with pytest.raises(ApplicationError, match="控件已改变"):
        await interact(client, "s", {"context_id": "c"}, VOM.replace("车间", "项目"), action)
    send.assert_awaited_once()


async def test_mcp_blocks_and_actions() -> None:
    """错误回执不能成为成功结果，调试类指令不得越过动作白名单。"""
    client = AsyncMock(spec=ClientSession)
    client.call_tool.return_value = CallToolResult(content=[
        TextContent(type="text", text='{"tab_id":1}'), TextContent(type="text", text=VOM),
    ])
    assert await invoke(client, "session", "sync") == ({"tab_id": 1}, VOM)
    client.call_tool.return_value.isError = True
    with pytest.raises(ApplicationError, match="未确认"):
        await invoke(client, "interact", "click")
    with pytest.raises(ApplicationError, match="未授权"):
        await invoke(client, "interact", "evaluate")
    assert client.call_tool.await_count == 2


async def test_wait_for_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    """连续的加载画面不能被误判为结果已就绪。"""
    monkeypatch.setattr("app.services.browserskill_page.SETTLE_SECONDS", 0)
    observe = AsyncMock(side_effect=[({}, text) for text in ("旧数据", "加载中", "加载中", "新数据", "新数据")])
    monkeypatch.setattr("app.services.browserskill_page.observe", observe)
    assert await settle(AsyncMock(), "s", URL) == ({}, "新数据")
    unchanged = AsyncMock(return_value=({}, "旧数据"))
    monkeypatch.setattr("app.services.browserskill_page.observe", unchanged)
    with pytest.raises(ApplicationError, match="未观察到"):
        await settle(AsyncMock(), "s", URL, "旧数据")


async def test_loaded_table_preserves_rows_and_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    """按列键而非 JSON 遍历顺序取值，并保留上游截断标志。"""
    target = {"kind": "table", "columns": ["编号", "设备"], "frame_url": URL, "target_id": "xt_1"}
    table: dict[str, Any] = {
        "source": {"page_url": URL, "frame_url": URL},
        "columns": [{"name": "编号", "key": "c1"}, {"name": "设备", "key": "c2"}],
        "coverage": {"truncated": True}, "rows": [{"c2": "设备", "c1": i} for i in range(20)],
    }
    sender = AsyncMock(side_effect=[({"source": {"page_url": URL}, "targets": [target]}, ""), (table, "")])
    monkeypatch.setattr("app.services.browserskill_page.invoke", sender)
    result, = await extract(AsyncMock(), "s", URL, ["设备"])
    assert result.truncated and len(result.rows) == 20 and result.rows[-1] == ["19", "设备"]


async def test_quality_projection_omits_unneeded_long_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """备注超过通用单元格上限也不能丢掉同一行的检验结果。"""
    from app.services.browserskill_page import QUALITY_COLUMNS

    target = {"kind": "table", "columns": ["检验日期", "异常描述"], "frame_url": URL, "target_id": "t"}
    table = {
        "source": {"page_url": URL, "frame_url": URL},
        "columns": [{"name": "检验日期", "key": "a"}, {"name": "异常描述", "key": "b"}],
        "coverage": {"truncated": False}, "rows": [{"a": "2026-12-01", "b": "备注" * 100}],
    }
    sender = AsyncMock(side_effect=[({"source": {"page_url": URL}, "targets": [target]}, ""), (table, "")])
    monkeypatch.setattr("app.services.browserskill_page.invoke", sender)
    result, = await extract(AsyncMock(), "s", URL, ["检验日期"], exact=True, projection=QUALITY_COLUMNS)
    assert not result.truncated and result.rows == [["2026-12-01"]]


async def test_overview_excludes_field_values_and_body_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """概览只允许返回同站点表头，不拼入输入值、表格正文或嵌套页面。"""
    target = {"kind": "table", "columns": ["编号", "设备"], "frame_url": URL}
    info = {"source": {"page_url": URL}, "targets": [target, {**target, "frame_url": "https://other.test/"}]}
    sender = AsyncMock(return_value=(info, ""))
    monkeypatch.setattr("app.services.browserskill_page.invoke", sender)
    state = {"state": {"url": URL, "title": "设备"}}
    text = VOM + '    table\n      StaticText "受限行"\n    Iframe\n      StaticText "跨站"\n    StaticText "正文"'
    view = await result_for(AsyncMock(), "s", {"operation": "overview"}, state, text)
    assert isinstance(view, BrowserPageOverview)
    assert view.table_headers == [["编号", "设备"]] and view.text == "产线\n设备\n正文"
    sender.assert_awaited_once()
