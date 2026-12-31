"""只在已核实的本轮表格上计算，不执行模型或网页提供的代码。"""

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.core.errors import ApplicationError
from app.schemas.browser_task import BrowserWorkflowTable

_DURATION = re.compile(r"(?:(\d+)小时)?(?:(\d+)(?:分钟|分))?")
MAX_PAGES = 500
MAX_ANALYSIS_ROWS = 100
ID_COLUMNS = ("告警记录编号", "记录编号", "编号", "ID")


def page_signature(table: BrowserWorkflowTable) -> bytes:
    """用同一行内容摘要判断分页延迟和跨页重复。"""
    return hashlib.sha256(json.dumps(table.rows, ensure_ascii=False).encode()).digest()


def minutes(value: str) -> int | None:
    """单位不明确的时长不能按零或按分钟猜测。"""
    parsed = _DURATION.fullmatch(value.replace(" ", ""))
    if not parsed or not any(parsed.groups()):
        return None
    return int(parsed[1] or 0) * 60 + int(parsed[2] or 0)


def _groups(values: list[str], durations: list[int]) -> dict[str, dict[str, Any]]:
    """分母使用同一业务区间内各行之和，空分母不计算百分比。"""
    groups: dict[str, dict[str, Any]] = {}
    total = sum(durations)
    for value, duration in zip(values, durations, strict=True):
        group = groups.setdefault(value or "未标注", {"次数": 0, "分钟": 0})
        group["次数"] += 1
        group["分钟"] += duration
    for group in groups.values():
        group["占比"] = f"{group['分钟'] / total:.2%}" if total else "无分母"
    return dict(sorted(groups.items(), key=lambda item: -item[1]["分钟"]))


def _in_window(values: list[str], dates: dict[str, str]) -> bool:
    """以页面回显的起止时间核验跨日记录，采用左闭右开区间。"""
    if "开始时间" not in dates or "结束时间" not in dates:
        return True
    try:
        start, end = (datetime.fromisoformat(dates[key]) for key in ("开始时间", "结束时间"))
        return start < end and all(start <= datetime.fromisoformat(value) < end for value in values)
    except (ValueError, TypeError):
        return False


def summarize(table: BrowserWorkflowTable, dates: dict[str, str]) -> dict[str, Any]:
    """按当前页核算，保留截断、无效时间和缺失值的证据。"""
    return calculate(table.columns, table.rows, dates, table.truncated)


def calculate(
    columns: list[str], rows: list[list[str]], dates: dict[str, str], truncated: bool,
) -> dict[str, Any]:
    """合并分页并核验记录标识，按原单位计算可证明的指标。"""
    result: dict[str, Any] = {"已读行数": len(rows), "截断": truncated, "页面时间": dates}
    if not rows:
        return result
    if len(columns) != len(set(columns)):
        return {**result, "限制": "重复表头，无法可靠对应字段"}
    data = {name: [row[i] for row in rows] for i, name in enumerate(columns)}
    for key in ID_COLUMNS:
        if key not in data:
            continue
        ids = set(data[key])
        if not all(ids):
            return {**result, "限制": "编号缺失，无法核实去重结果"}
        result["唯一编号数"] = len(ids)
        if all(re.fullmatch(r"\d{1,18}", item) for item in ids):
            result["唯一编号之和"] = sum(map(int, ids))
        if len(ids) != len(rows):
            return {**result, "限制": "存在重复编号，未累计重复行的时长"}
        break
    if "停机时长" not in data:
        return result
    if not _in_window(data.get("告警时间", []), dates):
        return {**result, "限制": "记录时间与页面统计区间不一致，未汇总时长"}
    durations = []
    for value in data["停机时长"]:
        duration = minutes(value)
        if duration is None:
            return {**result, "限制": "有停机时长缺失或单位无法确认，未汇总时长"}
        durations.append(duration)
    result["总分钟"] = sum(durations)
    for label, alternatives in (("分类", ("异常代码", "异常类型", "告警类型")), ("设备", ("产线", "设备"))):
        for name in alternatives:
            if name in data:
                result[label] = _groups(data[name], durations)
                break
    return result


@dataclass
class PageSet:
    """每次只处理刚落库的一页，跨页保留主键摘要、计数与有界的通用分析样本。"""

    pages: list[int] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    samples: list[list[list[str]]] = field(default_factory=list)
    signatures: set[bytes] = field(default_factory=set)
    identifiers: dict[str, bytes] = field(default_factory=dict)
    lines: Counter[str] = field(default_factory=Counter)
    ranges: list[str] = field(default_factory=list)
    totals: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    truncated: bool = False
    issue: str = ""
    duplicates: int = 0
    total_minutes: int = 0
    numeric: bool = True
    volume: int = 0

    def append(self, table: BrowserWorkflowTable, dates: dict[str, str] | None = None) -> None:
        """按完整页和业务编号两层去重，冲突时保留证据但禁止输出有歧义的汇总。"""
        if self.pages and table.columns != self.columns:
            raise ApplicationError("BSK_COLUMNS", "翻页后表头已变，停止合并。", 409)
        signature = page_signature(table)
        if signature in self.signatures:
            raise ApplicationError("BSK_DUPLICATE", "翻页前后数据相同，已停止重复读取。", 409)
        if len(self.pages) >= MAX_PAGES:
            raise ApplicationError("BSK_LIMIT", "达到单次读取页数上限。", 409)
        self.signatures.add(signature)
        self.columns = table.columns
        self.pages.append(len(table.rows))
        self.volume += len(table.rows)
        self.truncated |= table.truncated
        if len(set(self.columns)) != len(self.columns):
            self.issue = "重复表头，无法核实字段"
            return
        key = next((name for name in ID_COLUMNS if name in self.columns), None)
        rows = self._unique_rows(table, key) if key else table.rows
        if self.volume <= MAX_ANALYSIS_ROWS:
            self.samples.append(rows)
        else:
            self.samples.clear()
        if self.issue or not rows:
            return
        if "所属产线" in self.columns and key == "告警记录编号":
            index = self.columns.index("所属产线")
            self.lines.update(row[index] or "未标注" for row in rows)
        if "停机时长" in self.columns:
            part = calculate(self.columns, rows, dates or {}, table.truncated)
            if "限制" in part:
                self.issue = part["限制"]
                return
            self.total_minutes += part["总分钟"]
            for group in ("分类", "设备"):
                for label, item in part.get(group, {}).items():
                    total = self.totals.setdefault(group, {}).setdefault(label, {"次数": 0, "分钟": 0})
                    total["次数"] += item["次数"]
                    total["分钟"] += item["分钟"]

    def _unique_rows(self, table: BrowserWorkflowTable, key: str) -> list[list[str]]:
        """同一编号且内容相同只累计一次，不能默认保留两个冲突版本中的任何一个。"""
        index = self.columns.index(key)
        rows = []
        numbers = []
        for row in table.rows:
            identifier = row[index].strip()
            if not identifier:
                self.issue = "存在空编号，无法核实去重与汇总"
                continue
            if re.fullmatch(r"[0-9]{1,18}", identifier):
                numbers.append(identifier)
            else:
                self.numeric = False
            digest = hashlib.sha256(json.dumps(row, ensure_ascii=False).encode()).digest()
            if identifier in self.identifiers:
                self.duplicates += 1
                if self.identifiers[identifier] != digest:
                    self.issue = "同一编号对应不同内容，已停止汇总"
                continue
            self.identifiers[identifier] = digest
            rows.append(row)
        if key == "编号" and self.numeric:
            self.ranges.append(f"{min(numbers, key=int)}–{max(numbers, key=int)}" if numbers else "无记录")
        return rows

    def metrics(self, dates: dict[str, str]) -> dict[str, Any]:
        """按跨页唯一记录总数算占比，不能平均各页百分比。"""
        result: dict[str, Any] = {"每页行数": self.pages, "已读行数": self.volume, "页面时间": dates,
                                  "截断": self.truncated, "重复行数": self.duplicates}
        if self.issue:
            return {**result, "限制": self.issue}
        if self.identifiers:
            result["唯一编号数"] = len(self.identifiers)
            if self.numeric:
                result["唯一编号之和"] = sum(map(int, self.identifiers))
                if self.ranges:
                    result["每页编号范围"] = self.ranges
        if self.lines:
            result["产线告警统计"] = {
                label: {"次数": count, "占比": f"{count / self.lines.total():.2%}"}
                for label, count in self.lines.most_common()
            }
        if self.volume and "停机时长" in self.columns:
            result["总分钟"] = self.total_minutes
            for name, groups in self.totals.items():
                for item in groups.values():
                    item["占比"] = f"{item['分钟'] / self.total_minutes:.2%}" if self.total_minutes else "无分母"
                result[name] = dict(sorted(groups.items(), key=lambda pair: -pair[1]["分钟"]))
        return result
