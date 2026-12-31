"""在一个已授权的问答 Run 中执行本机只读查询，每步持久化并核验结果。"""

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.browser_navigation import QUALITY_TOPIC, menu_target, navigate, remember, route_key
from app.agents.browser_query import (
    SETUP_STEPS,
    Query,
    ask,
    batch_action,
    candidates,
    checked_window,
    choose,
    matches_selection,
    name,
    phase,
    requested_options,
)
from app.core.errors import ApplicationError
from app.models.browser import BrowserRecord
from app.schemas.auth import ResourceScope
from app.schemas.browser_task import BROWSER_TASK_TOOL, BrowserPageAction, BrowserWorkflowState
from app.schemas.chat import BrowserTaskClarification
from app.services.browser_metrics import PageSet, page_signature
from app.services.browser_read import READ_TTL, BrowserReadService, _digest, _now
from app.services.browser_tasks import BrowserTaskService, _bare_page_urls, conversation_entry
from app.services.browserskill_page import DATE_FIELDS, JUMP
from app.services.browserskill_tabs import release_borrowed
from app.services.browserskill_tasks import device_for, perform
from app.services.chat_agent import ChatAgentExecutor

MAX_REPOSITIONS = 3
MAX_ROW_POLLS = 10


def alarm_advice(answer: str, first: list[str]) -> str:
    """仅保留可核查的建议，避免匿名编号、错误排序或杜撰的数值混入统计。"""
    for sentence in re.split(r"[。！？\n]", answer):
        start = re.search(r"建议|(?:优先|重点|先)?(?:复核|核实|核查|核对|检查|排查|对照|比对)", sentence)
        if not start:
            continue
        advice = sentence[start.start():].strip("* ").removeprefix("建议").lstrip("：: ")
        advice = re.sub(r"LINE_\d+", lambda m: "上述产线" if m[0] in first else m[0], advice)
        if advice and not re.search(r"LINE_|并列|排名|最低|无法判定|\d+\s*(?:条|次|%)", advice, re.I):
            return "建议" + advice + "。"
    return ""


@dataclass
class BrowserAgent:
    """模型只能从已授权动作中选择。服务端负责判断完成、分批、停机和覆盖范围。"""

    executor: ChatAgentExecutor
    query: Query
    scope: ResourceScope
    service: BrowserTaskService
    history: list[BrowserPageAction] = field(default_factory=list)
    readings: PageSet = field(default_factory=PageSet)
    dates: dict[str, str] = field(default_factory=dict)
    focus: str = ""
    pager: dict[str, Any] = field(default_factory=dict)
    selections: dict[str, str] | None = None
    quality_groups: dict[str, Counter[str]] = field(default_factory=dict)
    inspection_orders: set[str] = field(default_factory=set)
    menu_path: list[str] = field(default_factory=list)
    last_signature: bytes = b""
    _active_task: dict[str, Any] = field(default_factory=dict, init=False, repr=False)

    async def _binding(self, db: AsyncSession, data: dict[str, Any]) -> str:
        """在每步派发前及结果保存前核对未取消的 Run、设备、空间和授权页。"""
        scope, conversation = await self.executor._scope_row(db)
        await self.service._require_workspace(db, scope)
        if (scope != self.scope or data.get("conversation_id") != str(conversation)
                or data.get("run_id") != str(self.executor.run_id) or not data.get("browserskill")
                or not data.get("automatic_target_confirmed") or data.get("url") != self.query.url
                or data.get("mode") != "local" or not data.get("bsk_device")):
            raise ApplicationError("BSK_SCOPE", "浏览器任务与当前授权不符。", 409)
        device = await device_for(db, scope, data["bsk_device"])
        if not device:
            raise ApplicationError("BSK_GONE", "请重新配对本机浏览器。", 409)
        return str(device.payload["browser_id"])

    async def _claim(
        self, previous: UUID, action: BrowserPageAction | None,
    ) -> tuple[UUID, str, dict[str, Any]]:
        """先提交领取事务，后续步骤有唯一索引，进程退出也不能自动重放输入。"""
        async with self.executor.factory.begin() as db:
            record = await self.service._get(db, self.scope, previous, lock=True)
            data = dict(record.payload)
            binding = await self._binding(db, data)
            if action is None:
                if data["status"] != "waiting_device" or data.get("dispatched") or data.get("confirm_action"):
                    raise ApplicationError("BSK_CLAIM", "该任务已被领取或需要确认。", 409)
            else:
                if data["status"] != "completed" or data["workflow_step"] != len(self.history) + 1:
                    raise ApplicationError("BSK_CLAIM", "任务步骤已改变。", 409)
                self.service._validate_workflow_action(action, record)
                data = {key: value for key, value in data.items()
                        if key not in {"result", "completed_at", "bsk_sent", "message", "blocker", "recovery",
                                       "recovery_page"}}
                step = data["workflow_step"] + 1
                data.update(action=action.model_dump(), workflow_step=step, table_focus=[self.focus],
                            data_epoch=int(phase(action) in {"query", "page", "jump"}))
                record = BrowserRecord(
                    id=uuid4(), user_id=self.scope.user_id, workspace_id=self.scope.workspace_id, kind="task",
                    lookup=_digest(f"bsk-step:{previous}"), expires_at=_now() + READ_TTL, payload={},
                )
                db.add(record)
            data.update(status="waiting_device", dispatched=True, agent_phase=phase(action))
            if self.query.quality:
                data["quality_query"] = True
            if phase(action) == "query" and self.query.start > 1:
                data.update(agent_phase="locate", data_epoch=0)
            record.payload = dict(data)
            identifier = record.id
        return identifier, binding, data

    def _accept(self, state: BrowserWorkflowState, data: dict[str, Any]) -> None:
        """不把查询之前的默认行、错日结果或重复页登记为分析来源。"""
        if data["agent_phase"] == "locate":
            self.pager = data["page_signals"].get("pager", {})
            self.selections = data["page_signals"].get("selections", {})
            return
        if data["agent_phase"] not in {"query", "page", "jump"}:
            return
        dates = data["page_signals"]["dates"]
        if self.query.end:
            window = checked_window(self.query, data["page_signals"])
            if (window["from"], window["to"]) != (self.query.day, self.query.end):
                raise ApplicationError("BSK_DATE", "查询后的起止日期与任务不一致。", 409)
            dates = {"开始日期": window["from"], "结束日期": window["to"]}
        elif self.query.day and not any(dates.get(key) == self.query.day for key in DATE_FIELDS):
            raise ApplicationError("BSK_DATE", "查询后的日期与目标不符，未汇总。", 409)
        start = dates.get("开始时间") or dates.get("开始日期")
        if self.query.day and start and start[:10] != self.query.day:
            raise ApplicationError("BSK_DATE", "页面起始日期与查询日不符，未汇总。", 409)
        if self.readings.pages and self.dates != dates:
            raise ApplicationError("BSK_DATE", "分页过程中筛选范围改变，已停止合并。", 409)
        if len(state.tables) != 1 or self.focus not in state.tables[0].columns:
            raise ApplicationError("BSK_COLUMNS", "未核实所需表格，已停止。", 409)
        signals = data["page_signals"]
        table = state.tables[0]
        selected = signals.get("selections", {})
        if self.selections is not None and selected != self.selections:
            raise ApplicationError("BSK_FILTER", "分页期间筛选条件发生变化。", 409)
        for key, value in requested_options(self.query).items():
            native = any(a.kind == "filter" and name(a) == key and a.value == value for a in self.history)
            if not native and not matches_selection(selected.get(key, ""), value):
                raise ApplicationError("BSK_FILTER", "查询条件无法复核。", 409)
            if key in table.columns and any(
                not matches_selection(row[table.columns.index(key)], value)
                and not (key == "所属产线" and "/" in value and value.split("/")[-1]
                         in row[table.columns.index(key)].split("/")) for row in table.rows
            ):
                raise ApplicationError("BSK_FILTER", "查询结果与条件冲突。", 409)
        pager = signals.get("pager", {})
        expected = len(self.readings.pages) + self.query.start
        if self.pager or pager or self.query.start > 1:
            if not pager or pager["number"] != expected or (
                self.pager and any(pager[k] != self.pager[k] for k in ("total", "size"))
            ):
                raise ApplicationError("BSK_PAGE", "页码不连续或数据总数改变。", 409)
            if len(table.rows) != min(pager["size"], pager["total"] - (expected - 1) * pager["size"]):
                raise ApplicationError("BSK_PAGE", "行数与页面分页不符。", 409)
        if self.query.quality:
            required = ("检验日期", "检验项目", "检验结果")
            if not all(table.columns.count(col) == 1 for col in required):
                raise ApplicationError("BSK_COLUMNS", "未核实质量明细列，已停止。", 409)
            for row in table.rows:
                day = row[table.columns.index("检验日期")]
                result = row[table.columns.index("检验结果")]
                if not (self.query.day <= day <= self.query.end and result in {"不合格", "不良", "NG", "复测合格"}):
                    raise ApplicationError("BSK_FILTER", "明细日期或检验结果与查询条件冲突。", 409)
        self.readings.append(table, dates)
        self.last_signature = page_signature(table)
        if self.query.quality and not self.readings.issue and not self.readings.truncated:
            self.menu_path = data.get("menu_path", [])
            data["quality_dates"] = [self.query.day, self.query.end]
            # 一张检验单可包含多项不合格，按检验项统计，不按单号合并。
            if "检验单号" in table.columns:
                self.inspection_orders.update(row[table.columns.index("检验单号")] for row in table.rows)
            for column in ("检验结果", "检验项目", "异常代码", "工序", "产线", "车间"):
                if column in table.columns:
                    index = table.columns.index(column)
                    counts = self.quality_groups.setdefault(column, Counter())
                    counts.update(row[index] or "未标注" for row in table.rows
                                  if column == "检验结果" or row[table.columns.index("检验结果")] != "复测合格")
        self.pager = pager
        self.selections = selected
        self.dates = dates

    def _awaiting_rows(self, state: BrowserWorkflowState, data: dict[str, Any]) -> bool:
        """有些列表先更新页码，再异步替换表格，旧行不能证明下一页已就绪。"""
        if data.get("agent_phase") not in {"page", "jump"} or not self.pager or not data.get("bsk_session"):
            return False
        pager = data["page_signals"].get("pager", {})
        if (pager.get("number") != self.pager["number"] + 1 or pager.get("total") != self.pager["total"]
                or pager.get("size") != self.pager["size"] or len(state.tables) != 1):
            return False
        table = state.tables[0]
        count = min(pager["size"], pager["total"] - (pager["number"] - 1) * pager["size"])
        return not table.truncated and (
            len(table.rows) != count or page_signature(table) in self.readings.signatures
        )

    def _reposition(self, state: BrowserWorkflowState, data: dict[str, Any]) -> int | None:
        """页码已前进但仍停在上一批行时，先退回已核实页，再用页码框定位一次。"""
        if not (self.query.quality and self.query.all_pages and self.pager and self.last_signature
                and data["agent_phase"] in {"page", "jump"} and len(state.tables) == 1):
            return None
        signals = data["page_signals"]
        pager = signals.get("pager", {})
        table = state.tables[0]
        if (not pager.get("jump") or pager["total"] != self.pager["total"] or pager["size"] != self.pager["size"]
                or table.columns != self.readings.columns or table.truncated
                or signals.get("selections", {}) != self.selections
                or page_signature(table) != self.last_signature):
            return None
        window = checked_window(self.query, signals)
        if (window["from"], window["to"]) != (self.query.day, self.query.end):
            return None
        previous = self.pager["number"]
        if pager["number"] == previous + 1:
            # 连接超时可能连续发生，重定位次数只按当前目标页计算，仍受整轮时间与步数限制。
            attempts = sum(phase(a) == "jump" and a.value == str(previous + 1) for a in self.history)
            if data["agent_phase"] == "jump" and attempts + 1 >= MAX_REPOSITIONS:
                return None
            return int(previous)
        if data["agent_phase"] == "jump" and pager["number"] == previous:
            return int(previous) + 1
        return None

    async def _step(
        self, previous: UUID, action: BrowserPageAction | None,
    ) -> tuple[UUID, dict[str, Any], BrowserWorkflowState | None]:
        """网络等待期间不占用事务，执行失败保留原因与最后一条可验证结果。"""
        identifier, binding, data = await self._claim(previous, action)
        self._active_task = data
        result = None
        try:
            target = QUALITY_TOPIC if self.query.quality else menu_target(self.query.goal)
            if action is None and target:
                view = await navigate(self, identifier, binding, data, target)
            else:
                view = await perform(self.service.browser, identifier, binding, data)
            if not isinstance(view, BrowserWorkflowState):
                raise ApplicationError("BSK_FORMAT", "页面返回格式异常。", 409)
            for _ in range(MAX_ROW_POLLS):
                if not self._awaiting_rows(view, data):
                    break
                async with self.executor.factory() as db:
                    if await self._binding(db, data) != binding:
                        raise ApplicationError("BSK_SCOPE", "重新观察时配对设备已变化。", 409)
                # 沿用原会话与标签，清除动作后只读，绝不重复点击下一页。
                probe = {**data, "action": None}
                refreshed = await perform(self.service.browser, identifier, binding, probe)
                if not isinstance(refreshed, BrowserWorkflowState) or probe["bsk_context"] != data["bsk_context"]:
                    raise ApplicationError("BSK_STALE", "重新观察时页面上下文发生变化。", 409)
                data.update(page_signals=probe["page_signals"], recovery="等待页码对应的明细加载")
                view = refreshed
            if position := self._reposition(view, data):
                # 两次定位均独立记账，旧行不进入本次数据来源。
                data.update(agent_phase="reposition", data_epoch=0, recovery_page=position,
                            recovery=f"核验并定位第 {position} 页")
                view = view.model_copy(update={"tables": []})
            else:
                self._accept(view, data)
            data.update(status="completed", result=view.model_dump(mode="json"), completed_at=_now().isoformat(),
                        dispatched=False, message="", blocker=None)
            result = view
        except ApplicationError as error:
            pending = error.code in {"BSK_LOGIN", "BSK_CHOOSE_TAB"} and action is None
            if pending and data.get("menu_steps") == []:
                # 入口等待用户选择或登录时，卡片先恢复首页控件，交回普通多步任务续接。
                data.pop("agent_phase", None)
            data.update(status="waiting_device" if pending else "cancelled",
                        blocker="login_required" if error.code == "BSK_LOGIN" and pending else "page_unavailable",
                        dispatched=bool(data.get("bsk_sent")), message=error.message)
        async with self.executor.factory.begin() as db:
            record = await self.service._get(db, self.scope, identifier, lock=True)
            await self._binding(db, data)
            if not record.payload.get("dispatched"):
                raise ApplicationError("BSK_CLAIM", "任务状态已变化，结果未登记。", 409)
            if (result is not None and data.get("menu_path") and data["agent_phase"] in {"query", "jump"}
                    and not self.readings.issue and not self.readings.truncated):
                # 首个有效查询页是持久化路径的最低条件，筛选不符时不得污染缓存。
                topic = data.get("menu_topic", data["menu_path"][-1])
                key = route_key(self.scope, self.query.url, data["bsk_device"], topic)
                await remember(db, self.scope, key, data["menu_path"])
            record.payload = data
        return identifier, data, result

    async def run(self, task: BrowserTaskClarification) -> str | BrowserTaskClarification:
        """跨页共用一次借用，在终态、取消或模型异常时归还；登录卡仍需使用原会话。"""
        waiting = False
        try:
            result = await self._read(task)
            waiting = isinstance(result, BrowserTaskClarification)
            return result
        finally:
            if not waiting and self._active_task.get("tab_status") == "borrowed":
                await release_borrowed(
                    self.service.browser.settings, UUID(self._active_task["workflow_id"]), self._active_task,
                )

    async def _read(self, task: BrowserTaskClarification) -> str | BrowserTaskClarification:
        """每一步只允许一个实际动作，达到目标、发生异常或无进展即终止。"""
        previous = task.browser_task_id
        action: BrowserPageAction | None = None
        reason = "达到操作上限"
        for _ in range(self.query.limit + SETUP_STEPS):
            previous, data, state = await self._step(previous, action)
            if state is None:
                if data["status"] == "waiting_device":
                    return task.model_copy(update={"question": data["message"]})
                reason = data["message"]
                break
            if action:
                self.history.append(action)
            if data["agent_phase"] == "reposition":
                pager = data["page_signals"]["pager"]
                action = BrowserPageAction(kind="filter", label=f"{pager['jump']} {JUMP}",
                                           value=str(data["recovery_page"]))
                continue
            if self.readings.pages:
                if self.readings.issue:
                    reason = "数据核对未通过"
                    break
                if self.readings.truncated:
                    reason = "页面结果已截断"
                    break
                if not self.readings.pages[-1]:
                    reason = "当前页没有记录"
                    break
                if self.pager and self.pager["number"] == self.pager["last"]:
                    reason = "已到末页"
                    break
                if len(self.readings.pages) >= self.query.limit:
                    reason = "达到本次读取页数上限"
                    break
            signals = data["page_signals"]
            try:
                if self.query.quality and self.query.all_pages and not data.get("bsk_borrowed"):
                    resize = batch_action(state, signals, self.history)
                    if resize:
                        action = resize
                        continue
                options = candidates(self.query, state, signals, self.history)
                if not options:
                    reason = "当前页面未识别到下一页控件" if self.readings.pages else "未识别到可用查询控件"
                    break
                # 已核实的连续分页只有一个合法动作，无需让模型反复看相同的分页按钮。
                if (self.readings.pages and (self.pager or self.query.all_pages) and len(options) == 1
                        and phase(options[0]) == "page"):
                    action = options[0]
                    continue
                action, self.focus = await choose(
                    self.executor, self.query, state, signals, self.history, options,
                    len(self.readings.pages), self.focus,
                )
            except ApplicationError as error:
                if error.code not in {"BSK_DATE", "BSK_PLAN", "BSK_FILTER"}:
                    raise
                reason = error.message
                break
        reason = reason.rstrip("。")
        if not self.readings.pages:
            return f"本机查询未完成。{reason}。没有可核实的结果，未进行汇总。"
        return await self._answer(reason)

    async def _answer(self, reason: str) -> str:
        """次数、百分比与覆盖范围由程序呈现，建议交给真实模型。"""
        stats = self.readings.metrics(self.dates)
        pages = self.readings.pages
        counts = "、".join(str(n) for n in stats["每页行数"])
        detail = f"（每页 {counts} 条）" if len(pages) <= 20 else ""
        lines = [f"本机查询已读取 **{len(pages)} 页，共 {stats['已读行数']} 条**{detail}。"
                 f"{reason}，统计仅覆盖已读取的记录。"]
        if self.pager:
            total = self.pager["total"]
            lines.append(f"筛选后页面显示共 {total} 条，已读第 {self.query.start} 至 {self.pager['number']} 页。")
            if not self.readings.issue and self.query.start == 1 and self.readings.volume == total and (
                total == 0 or stats.get("唯一编号数") == total
            ):
                lines.append("页码连续，已读唯一记录数与筛选总数一致。")
            elif (self.query.quality and not self.readings.truncated and not self.readings.issue
                  and self.query.start == 1 and self.readings.volume == total
                  and self.pager["number"] == self.pager["last"]):
                lines.append("页码连续，已读检验项行数与筛选总数一致。")
            elif self.query.all_pages:
                lines.append("未能核实全量覆盖，请仅按已读范围使用。")
        elif self.query.all_pages:
            lines.append("页面未提供可核对的总数，无法确认全量覆盖。")
        if stats["重复行数"]:
            lines.append(f"发现 {stats['重复行数']} 条重复编号，汇总不重复累计。")
        if len(pages) > 1 and self.readings.volume and not self.readings.identifiers:
            lines.append("未识别到可核对的记录编号，仅检查整页重复，无法核实跨页记录的唯一性。")
        if self.dates:
            lines.append("页面筛选条件为" + "，".join(f"{k.removeprefix('请选择')} {v}"
                                                       for k, v in self.dates.items()) + "。")
        if ranges := stats.get("每页编号范围"):
            details = "，".join(f"第{i}页 {v}" for i, v in enumerate(ranges, self.query.start))
            lines.append(f"编号范围为{details}。")
        if "限制" in stats:
            lines.append(str(stats["限制"]) + "。")
        if self.query.quality:
            return await self._quality_answer(lines)
        if "总分钟" in stats:
            hours, mins = divmod(stats["总分钟"], 60)
            lines.append(f"记录停机时长合计 **{stats['总分钟']} 分钟（{hours} 小时 {mins} 分钟）**。")
            for group in ("设备", "分类"):
                if not stats.get(group):
                    continue
                rows = [f"| {group} | 次数 | 停机分钟 | 时长占比 |", "|---|---:|---:|---:|"]
                for key, item in list(stats[group].items())[:20]:
                    label = re.sub(r"[|\n\r<>\[\]]", " ", key)
                    rows.append(f"| {label} | {item['次数']} | {item['分钟']} | {item['占比']} |")
                lines.append("\n".join(rows))
        if "唯一编号数" in stats:
            identifiers = f"去重后有 {stats['唯一编号数']} 个编号"
            if "唯一编号之和" in stats and re.search("编号之和|编号和|编号求和", self.query.goal):
                identifiers += f"，编号之和为 {stats['唯一编号之和']}"
            lines.append(identifiers + "。")
        context: dict[str, Any] = {
            "业务目标（已隐去用户提供的网址）": self.query.goal,
            "核算结果": stats, "停止原因": reason, "字段": self.readings.columns,
            "起始页": self.query.start, "最后读取页": self.query.start + len(pages) - 1,
            "筛选后总条数": self.pager.get("total"),
        }
        leaders: list[str] = []
        if "产线告警统计" in stats:
            rows = ["| 所属产线 | 告警次数 | 已读占比 |", "|---|---:|---:|"]
            for key, value in list(stats["产线告警统计"].items())[:50]:
                label = re.sub(r"[|\n\r<>\[\]]", " ", key)
                rows.append(f"| {label} | {value['次数']} | {value['占比']} |")
            if len(stats["产线告警统计"]) > 50:
                rows.append("\n仅列出告警次数最多的 50 条产线。")
            lines.append("\n".join(rows))
            # 排名和并列关系由计数决定，避免模型把不同的匿名分组误读为并列。
            ranks: dict[int, list[str]] = {}
            maximum = max(item["次数"] for item in stats["产线告警统计"].values())
            for index, (key, item) in enumerate(stats["产线告警统计"].items(), 1):
                if item["次数"] == maximum:
                    leaders.append(re.sub(r"[|\n\r<>\[\]]", " ", key))
                ranks.setdefault(item["次数"], []).append(f"LINE_{index:02d}")
            highest = "并列最高" if len(leaders) > 1 else "最高"
            label = "、".join(leaders[:10])
            if len(leaders) > 10:
                label += f"等 {len(leaders)} 条产线"
            unit = "各 " if len(leaders) > 1 else ""
            lines.append(f"已读记录中，{label}的告警次数{highest}（{unit}{maximum} 次）。")
            # 原问题还包含浏览器操作与排序要求。建议阶段只发送必要条件，避免模型重新解释统计。
            context = {
                "任务": {"查询条件": requested_options(self.query), "要求": "针对首组产线写一句现场核查建议"},
                "告警次数降序分组（同组并列）": list(ranks.values()),
            }
        elif "总分钟" not in stats and "限制" not in stats and (
            "每页编号范围" not in stats or any(col in self.query.goal for col in self.readings.columns if col != "编号")
        ):
            context["已读数据"] = self.readings.samples
        if stats["已读行数"] and "限制" not in stats:
            instruction = (
                "独立分析已读取数据。计数和汇总已由程序展示，只写一段最值得关注的现象和建议，"
                "不重复百分比，不猜测根因，不要发起新操作。不要评论网址或操作过程。"
                "有时间范围时严格沿用，不按自然日拆分。无时间范围时不要推测时间段。"
                "只对当前已读记录下结论，不根据编号范围推断中间记录连续或无遗漏。"
            )
            try:
                if leaders:
                    instruction = (
                        "程序已核实并列出要关注的产线。只针对这些产线，结合用户指定的告警条件，"
                        "写一句以“建议”开头的具体核查建议。不要再比较或报告排序、数量、代号、产线名称，"
                        "不猜测根因，不发起操作。"
                    )
                analysis = await ask(self.executor, instruction, context)
                if leaders:
                    analysis = alarm_advice(analysis, ranks[maximum])
                    if not analysis:
                        lines.append("模型未给出可验证的核查建议，以上排名按实际记录计算。")
                if analysis and not re.search("等待.*执行|请.*确认.*操作", analysis):
                    # 地址在送模前已移除，不能把模型对地址是否存在的猜测交付给用户。
                    lines.extend(
                        p for p in analysis.splitlines() if p.strip() and "网址" not in p and "网页地址" not in p
                    )
            except ApplicationError as error:
                if error.code in {"ACCESS_REVOKED", "TOOL_NOT_ALLOWED"}:
                    raise
                lines.append("本次模型分析未完成，已保留程序核算结果。")
        return "\n\n".join(lines)

    async def _quality_answer(self, lines: list[str]) -> str:
        """统计留在本机，只允许模型看匿名类别的相对顺序。"""
        if self.menu_path:
            lines.insert(0, "查询路径为" + " → ".join(self.menu_path) + "，按检验日期统计不合格检验项。")
        if not self.readings.volume or self.readings.issue or self.readings.truncated:
            return "\n\n".join(lines)
        if self.inspection_orders and "" not in self.inspection_orders:
            lines.append(f"涉及 **{len(self.inspection_orders)} 张检验单**，同一单可有多项。")
        results = self.quality_groups["检验结果"]
        lines.append("检验结果为" + "，".join(f"{k} {v} 项" for k, v in results.most_common())
                     + "。以下分类仅统计仍不合格的项目，排除复测合格项。缺少全部受检样本，无法推算不合格率。")
        ranks: dict[int, list[str]] = {}
        for column, counts in self.quality_groups.items():
            if column == "检验结果" or not counts:
                continue
            table = [f"| {column}（共 {len(counts)} 类，最多前 10 类） | 项数 | 不合格项占比 |", "|---|---:|---:|"]
            for i, (label, count) in enumerate(counts.most_common(10), 1):
                safe = re.sub(r"[|\n\r<>\[\]＊*_~" + chr(96) + "]", " ", label)
                table.append(f"| {safe} | {count} | {count / counts.total():.2%} |")
                if column == "检验项目":
                    ranks.setdefault(count, []).append(f"ITEM_{i:02d}")
            lines.append("\n".join(table))
        if not ranks:
            return "\n\n".join(lines)
        try:
            advice = await ask(
                self.executor, "针对排名靠前的不合格检验项目，用一句以建议开头的话提出具体复核方法。"
                "不报告数量、代号、原因或具体名称，不重复排名。",
                {"任务": "质量问题复核建议", "检验项目降序分组（同组并列）": list(ranks.values())},
            )
            if advice.startswith("建议") and not re.search(r"\d|ITEM|并列|首位|排名第|https?://|[<>]", advice):
                lines.append(advice[:250])
            else:
                lines.append("建议对照原始检验记录与复测结果，核实高频项目的判定标准和抽样范围。")
        except ApplicationError as error:
            if error.code in {"ACCESS_REVOKED", "TOOL_NOT_ALLOWED"}:
                raise
            lines.append("模型建议未生成，以上统计已在本机核算。")
        return "\n\n".join(lines)


async def run_browser_query(executor: ChatAgentExecutor, goal: str) -> str | BrowserTaskClarification | None:
    """只有单一明确且有配对的本机查询可直达执行器。其他任务继续使用原有分流。"""
    settings = executor.settings
    if not settings.browserskill_enabled or not settings.browser_pilot_enabled:
        return None
    query = Query.from_goal(goal)
    related = re.search("质量|不合格|质检|工序|检验项目|产线|异常代码|明细", goal)
    if not query and (_bare_page_urls(goal) or not related):
        return None
    async with executor.factory() as db:
        scope, conversation = await executor._scope_row(db)
        device = await device_for(db, scope)
        if not device:
            return None
        if not query:
            entry, dates = await conversation_entry(db, scope, conversation, device.id)
            query = Query.from_goal(goal, entry=entry, previous=dates)
            if not query:
                return None
    receipt = json.loads(await executor.invoke(BROWSER_TASK_TOOL, {"url": query.url, "operation": "workflow"}))
    if not receipt["ok"]:
        raise ApplicationError(receipt["error_code"], receipt.get("error_message") or "无法创建本机查询。", 409)
    task = BrowserTaskClarification.model_validate(receipt["data"]["clarification"])
    service = BrowserTaskService(BrowserReadService(executor.factory, settings))
    view = await service.get(scope, task.browser_task_id)
    if not view.browserskill or view.confirm_action or view.mode != "local":
        return task
    agent = BrowserAgent(executor, query, scope, service)
    return await agent.run(task)
