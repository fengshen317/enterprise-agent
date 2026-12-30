"""回归 BrowserSkill 0.7.1 的真实回执形状、授权和数据覆盖检查。"""

from typing import Any
from unittest.mock import AsyncMock

import pytest
from mcp import ClientSession
from mcp.types import CallToolResult, TextContent

from app.core.errors import ApplicationError
from app.schemas.browser_task import BrowserPageAction, BrowserPageOverview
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
