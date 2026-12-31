"""用实际组件的脱敏结构验证查询范围、分页证据和跨页核算。"""

from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.agents.browser_agent import BrowserAgent
from app.agents.browser_query import Query, batch_action, candidates, phase, requested_options
from app.core.errors import ApplicationError
from app.schemas.browser_task import BrowserWorkflowState, BrowserWorkflowTable
from app.services.browser_metrics import MAX_PAGES, PageSet
from app.services.browserskill_page import controls, page_signals, pagination, settle
from app.services.browserskill_tasks import perform

URL = "https://factory.test/list"
GOAL = f"请用本机浏览器打开 {URL} ，筛选告警状态为报警、状态为已确认，查询全部页，按产线汇总。"
FORM = '''@e1 textbox "请选择告警状态" [readonly] [empty]
@e2 textbox "请选择状态" [readonly] [empty]
@e3 button "查询"
@e4 textbox "请选择密码" [readonly]'''
OPTIONS = '''
  @e5 button "报警" [ctx: 待机 报警]
    @e6 button "报警" [ctx: 待机 报警]
  @e7 button "待机" [ctx: 待机 报警]
  @e8 button "待机 报警"'''
PAGER = '''StaticText "共 24 条"
@e20 textbox "请选择" [readonly] [filled] placeholder="请选择" ="10条/页"
@e21 button [disabled]
@e22 button "1 2 3"
@e23 button
@e24 spinbutton "1" ="1"
  StaticText "1"
StaticText "前往"
StaticText "页"'''


def state(text: str) -> BrowserWorkflowState:
    """只提供当前观察所得的动作。"""
    return BrowserWorkflowState(url=URL, title="列表", controls=controls(text), tables=[])


@pytest.mark.parametrize("phase_name", ["dropdown", "option", "page", "observe"])
async def test_wait_for_evidence_before_fast_read(monkeypatch: pytest.MonkeyPatch, phase_name: str) -> None:
    """动画结束、旧页稳定或地址未变都不能代替所需回执。"""
    prior, ready = FORM, FORM + OPTIONS
    params: dict[str, Any] = {}
    if phase_name == "option":
        prior = FORM + OPTIONS
        ready = FORM.replace("[empty]", '[filled] ="报警"', 1)
        params["selection"] = "报警"
    elif phase_name == "dropdown":
        params["dropdown"] = True
    elif phase_name == "page":
        prior = PAGER
        ready = PAGER.replace('spinbutton "1" ="1"', 'spinbutton "2" ="2"').replace('StaticText "1"', 'StaticText "2"')
        params["expected_page"] = 2
    else:
        params.update(initial_query=True, departed=URL)
        # 其他用例共用的敏感控件会触发登录拦截，这里只验证旧路由上的查询按钮。
        prior = FORM.split("@e4")[0]
        ready = prior + "\n" + PAGER
    old = ({"state": {"url": URL}}, prior + "\n临时变化")
    new = ({"state": {"url": URL + "#list"}}, ready)
    frames = AsyncMock(side_effect=[old, old, new, new])
    sleep = AsyncMock()
    monkeypatch.setattr("app.services.browserskill_page.observe", frames)
    monkeypatch.setattr("app.services.browserskill_page.asyncio.sleep", sleep)
    assert await settle(AsyncMock(), "s", URL, prior, **params) == new
    assert frames.await_count == 4
    delays = [c.args[0] for c in sleep.await_args_list]
    assert delays[0] < delays[-1] <= 0.35


@pytest.mark.parametrize("paged", [True, False])
async def test_query_shell_before_default_rows(monkeypatch: pytest.MonkeyPatch, paged: bool) -> None:
    """表头与筛选框可能先出现两帧，分页器随后才挂载；无分页页面也能完成。"""
    doc = {"state": {"url": URL + "#items"}}
    form = FORM.split("@e4")[0]
    shell = (doc, form)
    ready = (doc, form + "\n" + PAGER) if paged else shell
    frames = AsyncMock(side_effect=[shell, shell, ready, ready])
    monkeypatch.setattr("app.services.browserskill_page.observe", frames)
    monkeypatch.setattr("app.services.browserskill_page.asyncio.sleep", AsyncMock())
    assert await settle(AsyncMock(), "s", URL, initial_query=True, departed=URL) == ready
    assert frames.await_count == 4


async def test_quality_waits_for_initial_pager(monkeypatch: pytest.MonkeyPatch) -> None:
    """首屏的零条占位不应触发填写，否则默认行到达时控件状态已变。"""
    doc = {"state": {"url": URL}}
    shell = (doc, '@e3 button "查询"\nStaticText "共 0 条"')
    ready = (doc, '@e3 button "查询"\n' + PAGER)
    frames = AsyncMock(side_effect=[shell] * 6 + [ready] * 2)
    monkeypatch.setattr("app.services.browserskill_page.observe", frames)
    monkeypatch.setattr("app.services.browserskill_page.asyncio.sleep", AsyncMock())
    got = await settle(AsyncMock(), "s", URL, initial_query=True, departed=URL + "#home", wait_initial_rows=True)
    assert got == ready


async def test_late_option_cannot_be_accepted_as_selected(monkeypatch: pytest.MonkeyPatch) -> None:
    """列表关闭但所需值尚未回显时不得提前返回。"""
    frames = AsyncMock(return_value=({}, FORM))
    monkeypatch.setattr("app.services.browserskill_page.observe", frames)
    monkeypatch.setattr("app.services.browserskill_page.asyncio.sleep", AsyncMock())
    with pytest.raises(ApplicationError):
        await settle(AsyncMock(), "s", URL, FORM + OPTIONS, selection="报警")


@pytest.mark.parametrize(("total", "reads"), [(23, 2), (24, 4)])
async def test_early_query_needs_updated_total(monkeypatch: pytest.MonkeyPatch, total: int, reads: int) -> None:
    """有首屏总数变化才提前读取，只有外观变化时仍保留原先的最短等待。"""
    body = PAGER.replace("共 24 条", f"共 {total} 条") + "\n表格数据"
    frames = AsyncMock(return_value=({}, body))
    waits = AsyncMock()
    monkeypatch.setattr("app.services.browserskill_page.observe", frames)
    monkeypatch.setattr("app.services.browserskill_page.asyncio.sleep", waits)
    assert await settle(AsyncMock(), "s", URL, PAGER, previous_total=24) == ({}, body)
    assert frames.await_count == reads
    if total == 24:
        assert sum(call.args[0] for call in waits.await_args_list) >= 0.7


def test_pager_requires_evidence() -> None:
    """孤立按钮、禁用和多组页码不能触发自动翻页。"""
    assert pagination(PAGER)["number"] == 1
    assert pagination(PAGER)["next"] == "@e23"
    assert not pagination(PAGER + "\n" + PAGER)
    assert not pagination('@e23 button')
    assert not pagination(PAGER.replace('@e23 button', '@e23 button [disabled]'))["next"]
    assert not pagination(PAGER.replace("10条/页", "0条/页"))
    assert not pagination(PAGER.replace("1 2 3", "1 2 9"))


def test_batch_size_uses_only_pager_and_options() -> None:
    """仅从可信分页器进入，页面其他位置的同名动作无效。"""
    large = PAGER.replace("共 24 条", "共 54 条").replace('"1 2 3"', '"1 2 3 4 5 6"')
    assert not batch_action(state(PAGER), page_signals(PAGER), [])
    first = batch_action(state(large), page_signals(large), [])
    assert first and phase(first) == "size_open" and first.label == "@e20 每页条数"
    wrong = large + '\n@e31 button "50条/页"'
    with pytest.raises(ApplicationError, match="分页容量"):
        batch_action(state(wrong), page_signals(wrong), [first])
    expanded = wrong + '\n@e32 button "50条/页" [ctx: 10条/页 50条/页]\n@e33 button "10条/页 50条/页"'
    option = batch_action(state(expanded), page_signals(expanded), [first])
    assert option and phase(option) == "size_select" and option.label == "@e32 50条/页"
    with pytest.raises(ApplicationError, match="回显"):
        batch_action(state(large), page_signals(large), [first, option])


def test_dropdown_and_scoped_choices() -> None:
    """同名字段只按完整名称解析，禁止点到下拉框外同名按钮。"""
    q = Query.from_goal(GOAL)
    assert q and q.all_pages and q.limit == MAX_PAGES
    assert requested_options(q) == {"告警状态": "报警", "状态": "已确认"}
    first = candidates(q, state(FORM), page_signals(FORM), [])
    assert [item.label for item in first] == ["@e1 请选择告警状态", "@e2 请选择状态"]
    assert phase(first[0]) == "dropdown"
    text = FORM + '\n@e9 button "报警"' + OPTIONS
    values = candidates(q, state(text), page_signals(text), first[:1])
    assert [v.label for v in values] == ["@e5 报警"]
    with pytest.raises(ApplicationError):
        candidates(q, state(FORM), page_signals(FORM), first[:1] + values)


def test_cascade_requires_explicit_path() -> None:
    """逐层打开已命名的路径，不能将其他菜单项作为选项。"""
    q = Query.from_goal(f"请用本机浏览器打开 {URL} ，筛选所属产线为甲车间/甲线，查询前两页")
    assert q
    text = FORM + '\n@e9 textbox "请选择车间/产线" [readonly] [empty]'
    open_menu = candidates(q, state(text), page_signals(text), [])
    assert open_menu[0].label == "@e9 请选择车间/产线"
    text += '\nlist\n  @e10 menuitem "甲车间" [has-submenu]'
    parent = candidates(q, state(text), page_signals(text), open_menu)
    assert parent[0].label == "@e10 甲车间"
    text += '\nlist\n  @e11 menuitem "甲线"'
    child = candidates(q, state(text), page_signals(text), open_menu + parent)
    assert child[0].label == "@e11 甲线"


def test_page_ranges() -> None:
    """跳页按实际起点计数，不得把查询时的默认首页算入目标页。"""
    q = Query.from_goal(f"请用本机浏览器打开 {URL} ，查询第 3 到第 5 页并汇总")
    assert q and (q.start, q.limit) == (3, 3)
    assert Query.from_goal(GOAL.replace("全部页", "第5页到第2页")) is None
    assert Query.from_goal(GOAL.replace("全部页", "第0页")) is None
    single = Query.from_goal(GOAL.replace("全部页", "第三页"))
    assert single and single.start == 3 and single.limit == 1


def test_large_page_set_deduplicates_counts() -> None:
    """跨批次只累计一次，重复编号内容冲突不能继续生成排名。"""
    pages = PageSet()
    for i in range(40):
        rows = [[str(i), "甲"], [str(i + 1), "甲"]]
        pages.append(BrowserWorkflowTable(columns=["告警记录编号", "所属产线"], rows=rows, truncated=False))
    totals = pages.metrics({})
    assert totals["已读行数"] == 80 and totals["唯一编号数"] == 41
    assert totals["产线告警统计"]["甲"] == {"次数": 41, "占比": "100.00%"}
    assert totals["重复行数"] == 39
    pages.append(BrowserWorkflowTable(columns=["告警记录编号", "所属产线"], rows=[["1", "乙"]], truncated=False))
    assert "限制" in pages.metrics({}) and "产线告警统计" not in pages.metrics({})


@pytest.mark.parametrize("advanced", [True, False])
async def test_reobserve_lost_page_receipt(monkeypatch: pytest.MonkeyPatch, advanced: bool) -> None:
    """点击丢失回执时只重新观察，必须看到正确页码才允许读取，绝不再点一次。"""
    from app.services import browserskill_tasks as tasks

    browser = MagicMock()
    current = {"tab_id": "tab", "context_id": "ctx", "state": {"url": URL}}
    changed = PAGER.replace('spinbutton "1" ="1"', 'spinbutton "2" ="2"').replace('StaticText "1"', 'StaticText "2"')
    context = MagicMock()
    monkeypatch.setattr(tasks, "connect", MagicMock(return_value=context))
    monkeypatch.setattr(tasks, "observe", AsyncMock(return_value=(current, PAGER)))
    send = AsyncMock(side_effect=ApplicationError("BSK_ACTION_FAILED", "响应丢失", 409))
    monkeypatch.setattr(tasks, "interact", send)
    monkeypatch.setattr(tasks, "settle", AsyncMock(return_value=(current, changed if advanced else PAGER)))
    monkeypatch.setattr(tasks, "result_for", AsyncMock(return_value=state(changed)))
    payload: dict[str, Any] = {
        "operation": "workflow", "url": URL, "bsk_session": "sid", "agent_phase": "page",
        "bsk_context": "ctx", "bsk_tab": "tab", "action": {"kind": "click", "label": "@e23 下一页"},
        "page_signals": page_signals(PAGER),
    }
    if advanced:
        await perform(browser, uuid4(), "device", payload)
        assert payload["recovery"]
    else:
        with pytest.raises(ApplicationError):
            await perform(browser, uuid4(), "device", payload)
    assert send.await_count == 1


def test_refuse_drift_and_missing_rows() -> None:
    """即使模型选对了按钮，也不能将跳号、筛选漂移或未加载完整的行登记为来源。"""
    q = Query.from_goal(GOAL)
    assert q
    agent = BrowserAgent(MagicMock(), q, MagicMock(), MagicMock(), focus="告警记录编号")
    fields = ["告警记录编号", "告警状态", "状态"]
    table = BrowserWorkflowTable(columns=fields, rows=[[str(i), "报警", "已确认"] for i in range(10)], truncated=False)
    view = state(PAGER).model_copy(update={"tables": [table]})
    signals = page_signals(PAGER)
    signals["selections"] = requested_options(q)
    agent._accept(view, {"agent_phase": "query", "page_signals": signals})
    assert agent.readings.volume == 10
    for changes in ({"number": 3}, {"number": 2, "total": 25}, {"number": 2, "size": 20}):
        updated = dict(signals, pager={**signals["pager"], **changes})
        with pytest.raises(ApplicationError, match="页码"):
            agent._accept(view, {"agent_phase": "page", "page_signals": updated})
    second = dict(signals, pager={**signals["pager"], "number": 2})
    probe = {"agent_phase": "page", "page_signals": second, "bsk_session": "test"}
    assert agent._awaiting_rows(view, probe)
    assert not agent._awaiting_rows(view, {**probe, "page_signals": signals})
    assert not agent._awaiting_rows(view, {**probe, "agent_phase": "query"})
    with pytest.raises(ApplicationError, match="行数"):
        partial = view.model_copy(update={"tables": [table.model_copy(update={"rows": table.rows[:-1]})]})
        assert agent._awaiting_rows(partial, probe)
        agent._accept(partial, {"agent_phase": "page", "page_signals": second})
    with pytest.raises(ApplicationError, match="筛选"):
        agent._accept(view, {"agent_phase": "page", "page_signals": dict(second, selections={})})
    with pytest.raises(ApplicationError, match="条件冲突"):
        table.rows[0][1] = "待料"
        agent._accept(view, {"agent_phase": "page", "page_signals": second})
    assert agent.readings.volume == 10


def test_streaming_large_query_retains_no_raw_samples() -> None:
    """大批次只保留统计与编号摘要，不能把全量明细拼接进模型上下文。"""
    pages = PageSet()
    for i in range(120):
        rows = [[str(i), "甲" if i % 3 == 0 else "乙"]]
        pages.append(BrowserWorkflowTable(columns=["告警记录编号", "所属产线"], rows=rows, truncated=False))
    assert not pages.samples
    assert pages.metrics({})["产线告警统计"]["乙"] == {"次数": 80, "占比": "66.67%"}
