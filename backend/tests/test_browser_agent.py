"""自动查询只在明确的只读目标下执行，日期、分页和统计均从页面回执复核。"""

import pytest

from app.agents.browser_query import Query, candidates, unique_columns
from app.core.errors import ApplicationError
from app.schemas.browser_task import BrowserWorkflowState, BrowserWorkflowTable
from app.services.browser_metrics import PageSet, summarize
from app.services.browserskill_page import controls, page_signals

URL = "https://factory.test/#/report"
GOAL = f"请用本机浏览器打开 {URL} ，查一下2026年12月3日的设备停机告警，读取前两页并汇总停机时长。"
DATE_INPUT = '@e1 textbox "请选择日期" [filled] ="2026-12-03"'
CALENDAR = '\n'.join(['@e2 button "前一年"', '@e3 button "2026 年"', '@e4 button "12 月"']
                     + [f'@e{i + 20} button "{i // 2 + 1}"' for i in range(62)])
VOM = '\n'.join([DATE_INPUT, CALENDAR, '@e5 button "查询"', '@e6 button "下一页"',
                 '@e7 textbox "密码" ="123"', '@e8 textbox "开始时间" ="2026-12-03 05:30"',
                 '@e9 textbox "结束时间" ="2026-12-04 05:30"'])


def test_scope_and_pages() -> None:
    """明确区分单网址本机查询、未授权表单、云端及多目标。"""
    query = Query.from_goal(GOAL)
    assert query and query.url == URL and query.day == "2026-12-03" and query.limit == 2
    for text in (GOAL + " 请保存订单", GOAL.replace("本机", "云端"), GOAL + " 和 https://other.test/",
                 GOAL.replace("12月3", "13月3"), GOAL.replace("12月3", "12月3日到12月4"),
                 GOAL.replace("12月3", "12 月 3 日到 12 月 4"), GOAL + " 只预览，不要填写", GOAL + " 不要翻页"):
        assert Query.from_goal(text) is None
    spaced = Query.from_goal(GOAL.replace("2026年12月3日", "2026 年 12 月 3 日"))
    assert spaced and spaced.day == "2026-12-03"


def test_disambiguate_tables_before_acting() -> None:
    """多张表包含同名时间列时，只接受目标表独有的指标。"""
    query = Query.from_goal(GOAL)
    assert query
    headers = [["告警时间", "设备", "停机时长"], ["告警时间", "告警级别"]]
    assert unique_columns(query, headers) == ["停机时长"]
    assert unique_columns(query, headers * 2) == []
    selection = Query.from_goal(f"请用本机浏览器访问 {URL} ，筛选车间为甲车间，查询前两页并汇总编号范围")
    assert selection and unique_columns(selection, [["车间", "数量"], ["编号", "名称"]]) == ["编号"]
    form = BrowserWorkflowState(url=URL, title="", controls=controls(DATE_INPUT), tables=[])
    assert not candidates(query, form, page_signals(DATE_INPUT), [])
    missing = Query.from_goal(f"请用本机浏览器打开 {URL} ，查询物料编码 ABC123")
    assert missing
    with pytest.raises(ApplicationError):
        candidates(missing, form.model_copy(update={"controls": controls('@e5 button "查询"')}), {}, [])


def test_calendar_priority_and_safe_values() -> None:
    """拥挤页面的关键控件不能被重复导航、列头和日期格挤出，隐私值不出浏览器。"""
    text = "\n".join([f'@e{400 + i} button "导航{i}"' for i in range(150)] + [VOM])
    fields = controls(text)
    assert len(fields) <= 80
    assert {"@e5 查询", "@e6 下一页", "@e1 请选择日期", "@e24 3"} <= {x.label for x in fields}
    signals = page_signals(text)
    assert signals["calendar"] == "2026-12"
    assert signals["dates"]["结束时间"] == "2026-12-04 05:30"
    assert "123" not in str(signals)
    assert page_signals('@e1 textbox "备注" ="敏感"')["dates"] == {}


def test_actions_must_follow_observed_state() -> None:
    """数字按钮只限匹配年月的日历，完成筛选后不得回到填写阶段。"""
    query = Query.from_goal(GOAL)
    assert query
    state = BrowserWorkflowState(url=URL, title="", controls=controls(VOM), tables=[])
    signals = page_signals(VOM)
    first = candidates(query, state, signals, [])
    assert len(first) == 1 and first[0].value == "2026-12-03"
    days = candidates(query, state, signals, first)
    assert days and all(c.label.endswith(" 3") for c in days)
    with pytest.raises(ApplicationError):
        candidates(query, state, {**signals, "calendar": "2026-11"}, first)
    actions = [*first, days[0]]
    buttons = candidates(query, state, {**signals, "calendar": ""}, actions)
    assert [c.label for c in buttons] == ["@e5 查询"]
    assert [c.label for c in candidates(query, state, signals, actions + buttons)] == ["@e6 下一页"]


def test_business_window_and_missing_duration() -> None:
    """以业务时间范围包含次日凌晨，漏值或越界记录不能静默按零统计。"""
    columns = ["设备", "告警时间", "异常代码", "停机时长"]
    rows = [["甲", "2026-12-03 07:52", "故障", "6小时22分钟"],
            ["甲", "2026-12-03 06:07", "质量", "1小时17分钟"],
            ["甲", "2026-12-03 23:55", "换型", "33分钟"],
            ["甲", "2026-12-04 03:40", "换型", "1小时27分钟"]]
    table = BrowserWorkflowTable(columns=columns, rows=rows, truncated=False)
    result = summarize(table, page_signals(VOM)["dates"])
    assert result["总分钟"] == 579 and result["分类"]["故障"]["占比"] == "65.98%"
    assert result["分类"]["换型"]["分钟"] == 120
    table.rows[0][-1] = ""
    assert "总分钟" not in summarize(table, {})
    table.rows[0][-1] = "1分钟"
    table.rows[0][1] = "2026-12-05 02:00"
    assert "总分钟" not in summarize(table, page_signals(VOM)["dates"])


def test_paging_fences_repeats_and_keeps_duplicates() -> None:
    """整页相同停止，部分重复只在唯一编号口径去重，并核对编号和。"""
    page = BrowserWorkflowTable(columns=["编号", "名称"], rows=[["1", "甲"], ["2", "乙"]], truncated=False)
    pages = PageSet()
    pages.append(page)
    with pytest.raises(ApplicationError):
        pages.append(page)
    pages.append(page.model_copy(update={"rows": [["2", "乙"], ["3", "丙"]]}))
    assert len(pages.pages) == 2
    assert pages.metrics({})["唯一编号数"] == 3
    assert pages.metrics({})["唯一编号之和"] == 6
    assert pages.metrics({})["每页编号范围"] == ["1–2", "2–3"]
    with pytest.raises(ApplicationError):
        pages.append(page.model_copy(update={"columns": ["编号", "规格"]}))
