"""自动查询只在明确的只读目标下执行，日期、分页和统计均从页面回执复核。"""

from datetime import date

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


def test_query_defaults_to_local_without_silently_dropping_filters() -> None:
    """不写执行位置也能进入自动查询，不能把整月误当作网页默认日期。"""
    goal = f"从系统首页 {URL} 找到异常告警，查询前两页并分析"
    query = Query.from_goal(goal)
    assert query and query.limit == 2 and query.url == URL
    assert Query.from_goal("请使用云端浏览器" + goal) is None
    assert Query.from_goal("别用本地浏览器，" + goal) is None
    month = Query.from_goal(goal.replace("查询", "查询这个月的"), today=date(2026, 12, 20))
    assert month and (month.day, month.end) == ("2026-12-01", "2026-12-20")


def test_quality_intent_and_time_bounds() -> None:
    """自然语句只允许绑定已验证入口，整月按当地日历计算到今天。"""
    goal = "帮我查下这个月的工厂质量相关的问题"
    assert Query.from_goal(goal) is None
    for phrase, start, end in (
        ("这个月", "2024-03-01", "2024-03-03"), ("本周", "2024-02-26", "2024-03-03"),
        ("上月", "2024-02-01", "2024-02-29"), ("最近7天", "2024-02-26", "2024-03-03"),
        ("昨天", "2024-03-02", "2024-03-02"), ("今天", "2024-03-03", "2024-03-03"),
        ("2024-01-01至2024-01-20", "2024-01-01", "2024-01-20"),
    ):
        query = Query.from_goal(goal.replace("这个月", phrase), entry=URL, today=date(2024, 3, 3))
        assert query and query.quality and query.all_pages and (query.day, query.end) == (start, end)
    for text in (goal + "并删除", goal + "以及昨天", goal + "用云端浏览器", "今天有什么新闻", "查询订单",
                 goal.replace("这个月", "2024-01-03到2024-01-01"), "不要" + goal):
        assert Query.from_goal(text, entry=URL) is None


def test_range_pairs_with_repeated_names() -> None:
    """开始和结束时间重名时必须核实检验日期，未回显不得继续。"""
    query = Query.from_goal("帮我查下这个月的工厂质量相关的问题", entry=URL, today=date(2026, 12, 31))
    assert query
    vom = '\n'.join([
        'LabelText "完成检验时间："', '@e1 textbox "开始时间"', '@e2 textbox "结束时间"',
        'LabelText "检验日期："', '@e3 textbox "开始时间"', 'StaticText "-"', '@e4 textbox "结束时间"',
        '@e5 button "查询"',
    ])
    state = BrowserWorkflowState(url=URL, title="", controls=controls(vom), tables=[])
    start, = candidates(query, state, page_signals(vom), [])
    assert start.label == "@e3 开始时间" and start.value == "2026-12-01"
    with pytest.raises(ApplicationError, match="回显"):
        candidates(query, state, page_signals(vom), [start])
    with pytest.raises(ApplicationError, match="唯一"):
        candidates(query, state, page_signals(vom.replace("完成检验时间", "检验日期")), [])
    vom = vom.replace('@e3 textbox "开始时间"', '@e3 textbox "开始时间" [filled] ="2026-12-01"')
    end, = candidates(query, state, page_signals(vom), [start])
    assert end.label == "@e4 结束时间" and end.value == "2026-12-31"
    vom = vom.replace('@e4 textbox "结束时间"', '@e4 textbox "结束时间" [filled] ="2026-12-31"')
    submit, = candidates(query, state, page_signals(vom), [start, end])
    assert submit.label == "@e5 查询"
    follow = Query.from_goal("再按工序统计", entry=URL, previous=(query.day, query.end))
    assert follow and follow.quality and follow.end == query.end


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
