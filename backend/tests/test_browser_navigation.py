"""首页菜单只能提供导航提示，不得扩大当前任务的授权。"""

from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.agents import browser_navigation as nav
from app.agents.browser_agent import BrowserAgent, alarm_advice
from app.agents.browser_query import Query, choose
from app.core.errors import ApplicationError
from app.schemas.auth import ResourceScope
from app.schemas.browser_task import BrowserPageAction, BrowserWorkflowState, BrowserWorkflowTable

ROOT = "https://example.test/"
GOAL = "请用本机浏览器从系统首页进入，自主探索菜单找到异常告警，筛选状态为已确认，查询全部页"
MENU = '''@e1 menuitem "仓库管理"
@e2 menuitem "生产管理"
@e9 menuitem "生产监控" [has-submenu]
@e10 menuitem "提交订单"
@e11 menuitem "系统设置"
@e12 button "异常告警"
@e13 menuitem "用户明细" [disabled]'''


def test_target_and_menu_boundaries() -> None:
    """筛选值、按钮、写入项和直接打开的列表不能触发菜单跳转。"""
    assert nav.menu_target(GOAL) == "异常告警"
    assert nav.menu_target("请从首页找到「库存明细」页面，查询前两页") == "库存明细"
    assert not nav.menu_target("查询异常告警，筛选状态为已确认")
    assert not nav.menu_target("从首页找到系统设置，查询全部页")
    assert list(nav.menu_items(MENU).values()) == ["仓库管理", "生产管理", "生产监控"]
    assert not nav.menu_items('@e1 menuitem "退出登录"\n@e2 menuitem "删除"\n@e3 link "库存明细"')


def test_memory_requires_unique_visible_next_step() -> None:
    """模块已选中时可沿原路径继续，缺少、重名或禁用时仍需等待。"""
    plan = nav.MenuPlan("异常告警", ["生产管理", "生产监控", "异常告警"], route=["生产管理"])
    assert plan.next_visible(nav.menu_items(MENU))
    assert not plan.next_visible(nav.menu_items(MENU + '\n@e96 menuitem "生产监控"'))
    assert not plan.next_visible(nav.menu_items(MENU.replace("[has-submenu]", "[disabled]")))
    plan.route = ["仓库管理"]
    assert not plan.next_visible(nav.menu_items(MENU))
    plan.memory = []
    assert not plan.next_visible(nav.menu_items(MENU))


def test_key_is_scoped() -> None:
    """配对、用户、空间、入口和目标任一变化均不可复用导航。"""
    scope = ResourceScope(user_id=uuid4(), workspace_id=uuid4())
    pairs = [
        (scope, ROOT, "d", "目标"), (scope, ROOT, "e", "目标"), (scope, ROOT, "d", "另一个目标"),
        (scope, ROOT + "other", "d", "目标"), (ResourceScope(uuid4(), scope.workspace_id), ROOT, "d", "目标"),
        (ResourceScope(scope.user_id, uuid4()), ROOT, "d", "目标"),
    ]
    assert len({nav.route_key(*args) for args in pairs}) == len(pairs)


def test_ranking_only_matches_visible_labels() -> None:
    """模型格式变化时允许完整菜单名，但不能使用自编序号或名称片段。"""
    choices = {"@e12": "工单管理", "@e17": "资产监控"}
    assert nav.ranked_labels("资产监控，工单管理", choices) == ["资产监控", "工单管理"]
    assert nav.ranked_labels('["@e17", "@e99", "@e17"]', choices) == ["资产监控"]
    assert nav.ranked_labels("17 12 @e1 监控", choices) == []


def test_advice_does_not_rewrite_rank() -> None:
    """保留针对首位的可用建议，排除错误排名和模型编造的其他产线。"""
    reply = "多条产线并列。建议核对LINE_01的领料时间。"
    assert alarm_advice(reply, ["LINE_01"]) == "建议核对上述产线的领料时间。"
    assert alarm_advice("优先核查领料时间。", ["LINE_01"]) == "建议优先核查领料时间。"
    assert not alarm_advice("建议核对LINE_09的领料时间。", ["LINE_01"])
    assert not alarm_advice("建议先看并列的五条产线。", ["LINE_01"])


async def test_replay_rebinds_and_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """只按名称在当前候选中匹配，缓存失效时重排，模型越界引用不产生操作。"""
    rank = AsyncMock(return_value="@e999 @e2 @e1")
    monkeypatch.setattr(nav, "ask", rank)
    plan = nav.MenuPlan("异常告警", ["生产管理", "生产监控", "异常告警"])
    assert await plan.pick(MagicMock(), MENU) == ("@e2", "生产管理")
    assert await plan.pick(MagicMock(), MENU.replace("@e9", "@e80")) == ("@e80", "生产监控")
    assert await plan.pick(MagicMock(), MENU + '\n@e99 menuitem "异常告警"') == ("@e99", "异常告警")
    assert plan.status == "hit" and plan.route == ["生产管理", "生产监控", "异常告警"]
    rank.assert_not_called()
    stale = nav.MenuPlan("异常告警", ["已移除", "异常告警"])
    assert await stale.pick(MagicMock(), MENU) == ("@e2", "生产管理")
    assert stale.status == "stale"
    rank.assert_awaited_once()
    with pytest.raises(ApplicationError):
        await stale.pick(MagicMock(), '@e1 menuitem "删除"')


async def test_semantic_leaf_excludes_reports_and_dangerous_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    """质量问题匹配页面用途，模型只能从当前明细候选选择一次点击。"""
    rank = AsyncMock(return_value="@e24")
    monkeypatch.setattr(nav, "ask", rank)
    plan = nav.MenuPlan(nav.QUALITY_TOPIC, [], roots={"生产管理"}, module="生产管理", route=["生产管理"])
    text = MENU + '\n@e21 menuitem "不合格分析"\n@e22 menuitem "删除不良"\n@e24 menuitem "缺陷明细"'
    assert await plan.pick(MagicMock(), text) == ("@e24", "缺陷明细")
    assert rank.await_args.args[-1]["候选菜单"] == {"@e24": "缺陷明细"}
    assert plan.route == ["生产管理", "缺陷明细"]


async def test_quality_item_counts_and_privacy(monkeypatch: pytest.MonkeyPatch) -> None:
    """同单多项保留，复测通过项单列，判定不符时不得扩大统计范围。"""
    query = Query("查本月质量问题", ROOT, "2026-12-01", 10, end="2026-12-31", quality=True)
    agent = BrowserAgent(MagicMock(), query, MagicMock(), MagicMock(), focus="检验日期")
    window = {"label": "检验日期", "from": query.day, "to": query.end}
    data = {"agent_phase": "query", "page_signals": {"dates": {}, "windows": {"a": window}}}
    table = BrowserWorkflowTable(
        columns=["检验日期", "检验单号", "检验项目", "检验结果"], truncated=False,
        rows=[[query.day, "单甲", "项目一", "不合格"], [query.day, "单甲", "项目二", "复测合格"]],
    )
    state = BrowserWorkflowState(url=ROOT, title="", controls=[], tables=[table])
    agent._accept(state, data)
    ask = AsyncMock(return_value="建议复检。")
    monkeypatch.setattr("app.agents.browser_agent.ask", ask)
    answer = await agent._answer("已到末页")
    assert "1 张检验单" in answer and "不合格 1 项" in answer and "复测合格 1 项" in answer
    assert "项目一" in answer and "项目二" not in answer
    assert ask.await_args.args[-1] == {"任务": "质量问题复核建议", "检验项目降序分组（同组并列）": [["ITEM_01"]]}
    agent.query = replace(query, all_pages=True)
    agent.pager = {"number": 1, "total": 4, "size": 2, "jump": "@e1"}
    signals = {**data["page_signals"], "pager": {**agent.pager, "number": 2}}
    assert agent._reposition(state, {"agent_phase": "page", "page_signals": signals}) == 1
    assert agent._reposition(state, {"agent_phase": "jump", "page_signals": signals}) == 1
    agent.history = [BrowserPageAction(kind="filter", label="@e1 跳转页码", value="2")] * 2
    assert agent._reposition(state, {"agent_phase": "jump", "page_signals": signals}) is None
    assert agent._reposition(state, {"agent_phase": "jump", "page_signals": {**signals, "pager": agent.pager}}) == 2
    drift = {**signals, "selections": {"a": 1}}
    assert agent._reposition(state, {"agent_phase": "page", "page_signals": drift}) is None
    agent.pager = {}
    table.rows[0][0] = "2026-11-30"
    with pytest.raises(ApplicationError, match="日期"):
        agent._accept(state, data)
    window["to"] = "2027-01-01"
    with pytest.raises(ApplicationError, match="起止日期"):
        agent._accept(state, data)


async def test_form_reuses_locked_column(monkeypatch: pytest.MonkeyPatch) -> None:
    """首次锁列后唯一合法选项无需再次请求模型，表头漂移仍要停止。"""
    ask = AsyncMock(return_value='{"label":"@e1 请选择状态","column":"编号"}')
    monkeypatch.setattr("app.agents.browser_query.ask", ask)
    state = BrowserWorkflowState(url=ROOT, title="公司名称", controls=[], tables=[], available_headers=[["编号"]])
    q = Query(GOAL, ROOT, "", 10)
    first = BrowserPageAction(kind="click", label="@e1 请选择状态")
    option = BrowserPageAction(kind="click", label="@e2 已确认")
    _, column = await choose(MagicMock(), q, state, {}, [], [first], 0, "")
    assert await choose(MagicMock(), q, state, {}, [first], [option], 0, column) == (option, "编号")
    ask.assert_awaited_once()
    assert "公司名称" not in str(ask.await_args)
    state.available_headers = [["其他"]]
    with pytest.raises(ApplicationError):
        await choose(MagicMock(), q, state, {}, [first], [option], 0, column)


@pytest.mark.parametrize("second", [1, 2])
async def test_rank_is_local_even_when_model_misreads_ties(monkeypatch: pytest.MonkeyPatch, second: int) -> None:
    """模拟模型误报并列，只有本机计数决定首位和并列关系。"""
    agent = BrowserAgent(MagicMock(), Query(GOAL, ROOT, "", 10), MagicMock(), MagicMock())
    agent.readings.lines.update({"甲生产线": 2, "乙生产线": second, "丙生产线": 1})
    agent.readings.pages.append(3 + second)
    agent.readings.volume = 3 + second
    reply = AsyncMock(return_value="三条产线全部并列，无法判定。")
    monkeypatch.setattr("app.agents.browser_agent.ask", reply)
    answer = await agent._answer("已到末页")
    assert "全部并列" not in answer and "甲生产线" in answer
    assert ("并列最高" in answer) == (second == 2)
    assert "甲生产线" not in str(reply.await_args) and "乙生产线" not in str(reply.await_args)
