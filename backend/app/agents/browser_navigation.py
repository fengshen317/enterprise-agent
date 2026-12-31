"""首页查询只沿当次可见菜单探索，历史路径没有执行权限。"""

import asyncio
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.browser_query import ask
from app.core.errors import ApplicationError
from app.models.browser import BrowserRecord
from app.schemas.auth import ResourceScope
from app.schemas.browser_task import BrowserTaskResult, BrowserWorkflowState
from app.services.browser_read import _digest, _now, _owned
from app.services.browser_tasks import _tab_key
from app.services.browserskill import connect, invoke
from app.services.browserskill_page import (
    _BLOCKED,
    _BUSY,
    _NODE,
    _PRIVATE,
    EARLY_POLLS,
    observe,
    require_readable_page,
    result_for,
    settle,
    verify_page,
)
from app.services.browserskill_tabs import open_target
from app.services.chat_agent import ChatAgentExecutor

if TYPE_CHECKING:
    from app.agents.browser_agent import BrowserAgent

MAX_MENU_STEPS = 55
MENU_TTL = timedelta(days=7)
MENU_KIND = "bsk_menu"
QUALITY_TOPIC = "质量问题与不合格检验明细"
_DETAIL = re.compile(r"不合格|缺陷|不良|质量(?:异常|问题)")
_SUMMARY = re.compile(r"分析|统计|报表|概览|汇总|趋势|标准|方案|规则|字典|原因库|维护")
_QUALITY_MODULE = re.compile("质量|品质|质检|品控|检验")
HOME_POLLS = 24
CHANGE_POLLS = 10
POLL_SECONDS = 0.45
_DENY = re.compile(
    r"注销|退出|登出|账号|权限|配置|新增|编辑|修改|新建|导入|导出|重置|启用|关闭|停用|下载|上传|清除|批量|"
    r"删除|审批|创建|领取|重启|设置|打印|切换|签到|打卡|响应|确认|保存|安全中心|个人中心|执行|运行脚本|"
    r"log\s*out|sign\s*out|add|edit|remove|create|import|export|reset|settings|disable|enable|approve|download|upload",
    re.I,
)
_TARGET = re.compile(
    r"(?:找到|查找|定位到|进入|打开)\s*[「“《\"]?([\w（）() -]{2,32}?)[」”》\"]?(?:页面|列表页)?"
    r"(?=[，,。；;]|$|\s*(?:并|然后|筛选|查询))"
)
_RANK = (
    "按目标页面的业务用途给候选菜单排序。区分实时状态监测与事后维修、质量检验、统计报表、基础配置。"
    "识别业务对象和业务阶段，生产中发生的事件优先考虑实时运行、效能和监测类模块，"
    "维修保养类模块主要处理事后工单。按可能性降序输出全部候选的原始引用，"
    "格式示例 @e123 @e78 @e6。不要重编号，不要解释。"
)


def safe_label(label: str) -> bool:
    """菜单不能携带地址、指令或明显的身份信息。"""
    return bool(re.fullmatch(r"[\w（）() -]{1,32}", label)) and not any(
        rule.search(label) for rule in (_BLOCKED, _PRIVATE, _DENY)
    )


def menu_target(goal: str) -> str:
    """仅在明确要求从首页或菜单找页面时提取完整目标，不把筛选值当作页面。"""
    intent = re.search(r"首页|主页|菜单", goal)
    if not intent:
        return ""
    for match in _TARGET.finditer(goal, intent.end()):
        title = match[1].strip()
        if safe_label(title) and title not in {"菜单", "系统首页", "首页", "主页"}:
            return title
    return ""


def menu_items(text: str) -> dict[str, str]:
    """排除历史快捷按钮、禁用菜单和具有写入含义的入口。"""
    items = {}
    for line in text.splitlines():
        if match := _NODE.fullmatch(line):
            ref, role, label, flags = match.groups()
            if role == "menuitem" and "disabled" not in flags and safe_label(label):
                items[ref] = label
    return items


def ranked_labels(reply: str, choices: dict[str, str]) -> list[str]:
    """兼容模型返回完整菜单名或动态引用，禁止按序号猜测或模糊命中。"""
    tokens = re.split(r"""[\s,，、;；"'\[\]]+""", reply.strip())
    names = [choices.get(token, token) for token in tokens]
    return list(dict.fromkeys(label for label in names if label in choices.values()))


def route_key(scope: ResourceScope, home: str, device: str, target: str) -> str:
    """租户、用户、配对、完整入口及业务页必须一致才能获得提示。"""
    return _digest(json.dumps([MENU_KIND, str(scope.workspace_id), str(scope.user_id), device, _tab_key(home), target]))


async def recall(db: AsyncSession, scope: ResourceScope, key: str, target: str) -> list[str]:
    """失效、损坏或不再安全的路径不参与排序。"""
    row = await db.scalar(_owned(scope, MENU_KIND).where(BrowserRecord.lookup == key))
    labels = row.payload.get("labels") if row else None
    if (isinstance(labels, list) and 0 < len(labels) <= MAX_MENU_STEPS
            and (labels[-1] == target or target == QUALITY_TOPIC)
            and all(isinstance(s, str) and safe_label(s) for s in labels)):
        return list(labels)
    return []


async def remember(db: AsyncSession, scope: ResourceScope, key: str, labels: list[str]) -> None:
    """仅在查询结果通过核对后更新，绝不缓存页面数据、地址和动态引用。"""
    values = {"payload": {"labels": labels}, "expires_at": _now() + MENU_TTL}
    await db.execute(insert(BrowserRecord).values(
        id=uuid4(), workspace_id=scope.workspace_id, user_id=scope.user_id, kind=MENU_KIND, lookup=key, **values,
    ).on_conflict_do_update(index_elements=[BrowserRecord.lookup], set_=values))


@dataclass
class MenuPlan:
    """一次排序一组同级候选，每一步仍使用最新观察中的唯一引用。"""

    target: str
    memory: list[str]
    roots: set[str] = field(default_factory=set)
    tried: set[tuple[str, str]] = field(default_factory=set)
    orders: dict[str, list[str]] = field(default_factory=dict)
    route: list[str] = field(default_factory=list)
    status: str = "miss"
    module: str = ""
    destination: str = ""
    rejected: set[str] = field(default_factory=set)

    def next_visible(self, items: dict[str, str]) -> bool:
        """原模块可能已展开，路径前缀吻合且下一项可唯一定位时无需等待菜单变化。"""
        depth = len(self.route)
        return (
            depth < len(self.memory) and self.route == self.memory[:depth]
            and list(items.values()).count(self.memory[depth]) == 1
        )

    async def pick(self, executor: ChatAgentExecutor, text: str) -> tuple[str, str]:
        """缓存只改变可用候选的优先级，找不到旧路径时从当前层重新探索。"""
        items = menu_items(text)
        folders = {m[1] for line in text.splitlines() if (m := _NODE.fullmatch(line)) and "[has-submenu]" in m[4]}
        if not self.roots:
            previous = None
            for ref, label in items.items():
                number = int(ref[2:])
                if ref in folders or (previous is not None and number != previous + 1):
                    break
                self.roots.add(label)
                previous = number
        self.destination = ""
        if self.target == QUALITY_TOPIC:
            leaves = {k: v for k, v in items.items() if k not in folders and v not in self.roots
                      and v not in self.rejected and _DETAIL.search(v) and not _SUMMARY.search(v)}
            if leaves:
                if self.memory and self.memory[-1] in leaves.values():
                    self.destination = self.memory[-1]
                else:
                    context = {"目标页面": self.target, "当前模块": self.module, "候选菜单": leaves}
                    choice = await ask(executor, "选择一个最适合逐项核实质量问题的明细列表。优先不合格明细，"
                                       "不要选概览和汇总。仅返回一个候选原始引用如 @e8，没有则返回无。", context)
                    selected = ranked_labels(choice, leaves)
                    if len(selected) == 1:
                        self.destination = selected[0]
                    else:
                        self.rejected.update(leaves.values())
        else:
            self.destination = self.target
        targets = [ref for ref, label in items.items() if label == self.destination and ref not in folders]
        if len(targets) > 1:
            raise ApplicationError("BSK_MENU", "当前有多个同名页面，无法确定目标。", 409)
        if targets:
            self.route.append(self.destination)
            if self.memory:
                self.status = "hit" if self.memory == self.route else "stale"
            return targets[0], self.destination

        children = {k: v for k, v in items.items() if k in folders and v not in self.roots
                    and (self.module, v) not in self.tried}
        roots = {k: v for k, v in items.items() if v in self.roots and ("", v) not in self.tried}
        if self.target == QUALITY_TOPIC and any(_QUALITY_MODULE.search(v) for v in self.roots):
            # 站点有专用质量模块时，找不到明细也不能遍历其他业务或主数据模块。
            roots = {k: v for k, v in roots.items() if _QUALITY_MODULE.search(v)}
            if not self.module:
                children = {}
        group = bool(children and (self.module or not roots))
        choices = children if group else roots
        counts = Counter(choices.values())
        choices = {k: v for k, v in choices.items() if counts[v] == 1}
        if not choices:
            raise ApplicationError("BSK_MENU", "可见菜单中没有可继续核验的唯一入口。", 409)
        parent = self.module if group else ""
        chosen = ""
        if self.memory:
            index = len(self.route)
            if index < len(self.memory) - 1 and self.memory[index] in choices.values():
                chosen = self.memory[index]
            else:
                self.status, self.memory = "stale", []
        if not chosen:
            order = self.orders.get(parent, [])
            if not any(label in choices.values() for label in order):
                order = list(choices.values())
                if len(choices) > 1:
                    context = {"目标页面": self.target, "当前模块": parent, "候选菜单": choices}
                    instruction = _RANK
                    if self.target == QUALITY_TOPIC:
                        instruction += "优先考虑实际进行检验的模块，其次考虑过程控制和统计指标。"
                    ranked = ranked_labels(await ask(executor, instruction, context), choices)
                    if not ranked:
                        retry = "上一次格式无效。按相关度排序，只返回候选菜单名称原文，用中文逗号分隔。"
                        ranked = ranked_labels(await ask(executor, _RANK + retry, context), choices)
                    if not ranked:
                        raise ApplicationError("BSK_MENU", "模型未选出当前可见的菜单。", 409)
                    order = list(dict.fromkeys(ranked + order))
                self.orders[parent] = order
            chosen = next(name for name in order if name in choices.values())
        self.tried.add((parent, chosen))
        if not group:
            self.module = chosen
            self.route = [chosen]
        else:
            # 同层试错不写入记忆，只保留最后展开的目录。
            self.route = ([self.module] if self.module else []) + [chosen]
        return next(ref for ref, label in choices.items() if label == chosen), chosen


def check_menu(state: dict[str, Any], text: str, tab: str) -> None:
    """登录或标签切换后不能继续导航。"""
    if state["tab_id"] != tab:
        raise ApplicationError("BSK_STALE", "菜单探索期间标签页已切换。", 409)
    require_readable_page(state["state"]["url"], text)


async def navigate(
    agent: "BrowserAgent", identifier: UUID, binding: str, data: dict[str, Any], target: str,
) -> BrowserTaskResult:
    """只允许从明确授权的入口探索同源菜单，模型等待期间不持有数据库事务。"""
    home = agent.query.url
    workflow = UUID(data["workflow_id"]) if data.get("workflow_id") else identifier
    settings = agent.service.browser.settings
    key = route_key(agent.scope, home, data["bsk_device"], target)
    async with agent.executor.factory() as db:
        plan = MenuPlan(target, await recall(db, agent.scope, key, target))
    trace: list[str] = []
    data["menu_steps"] = trace
    async with connect(settings, workflow, initial=True) as client:
        sid = await open_target(client, binding, data, home)
        previous: dict[str, str] = {}
        for delay in EARLY_POLLS + (POLL_SECONDS,) * HOME_POLLS:
            await asyncio.sleep(delay)
            state, text = await observe(client, sid, home)
            check_menu(state, text, data.setdefault("bsk_tab", state["tab_id"]))
            if data.get("bsk_borrowed") and _tab_key(state["state"]["url"]) != _tab_key(home):
                raise ApplicationError("BSK_STALE", "借用期间首页已变化，未操作其他页面。", 409)
            current = menu_items(text)
            if current and current == previous and not _BUSY.search(text):
                break
            previous = current
        else:
            raise ApplicationError("BSK_MENU", "首页未发现稳定的可用菜单。", 409)
    tab = state["tab_id"]
    for _ in range(MAX_MENU_STEPS):
        ref, label = await plan.pick(agent.executor, text)
        async with agent.executor.factory() as db:
            if await agent._binding(db, data) != binding:
                raise ApplicationError("BSK_SCOPE", "配对设备已变化。", 409)
        async with connect(settings, workflow) as client:
            before, snapshot = await observe(client, sid, home)
            check_menu(before, snapshot, tab)
            old_url = before["state"]["url"]
            if (before["context_id"] != state["context_id"] or old_url != state["state"]["url"]
                    or menu_items(snapshot) != menu_items(text) or menu_items(snapshot).get(ref) != label):
                raise ApplicationError("BSK_STALE", "菜单引用已变化，未执行点击。", 409)
            trace.append(label)
            try:
                await invoke(
                    client, "interact", "click", session=sid, context=before["context_id"], params={"ref": ref},
                )
            except ApplicationError as error:
                if error.code != "BSK_ACTION_FAILED":
                    raise
                # 回执丢失只复查同一页，不能重放点击。
            if label == plan.destination:
                # 终点依赖查询控件和新路由，不要求新页面仍包含原菜单。直接沿用已核验的稳定快照。
                state, text = await settle(
                    client, sid, home, initial_query=True, departed=old_url, wait_initial_rows=agent.query.quality,
                )
                check_menu(state, text, tab)
                destination = state["state"]["url"]
                verify_page(destination, home)
                if _tab_key(destination) == _tab_key(old_url):
                    raise ApplicationError("BSK_MENU", "未核实目标查询页的路由变化。", 409)
                view = await result_for(client, sid, data, state, text)
                if target == QUALITY_TOPIC:
                    for _ in range(3):
                        if isinstance(view, BrowserWorkflowState) and view.available_headers:
                            break
                        await asyncio.sleep(POLL_SECONDS)
                        state, text = await observe(client, sid, home)
                        check_menu(state, text, tab)
                        if state["state"]["url"] != destination:
                            raise ApplicationError("BSK_STALE", "等待明细表头期间页面发生变化。", 409)
                        view = await result_for(client, sid, data, state, text)
                    if not isinstance(view, BrowserWorkflowState) or not any(
                        "检验日期" in columns and ("检验单号" in columns or "检验项目" in columns)
                        for columns in view.available_headers
                    ):
                        # 语义匹配只是候选，落地后必须看见检验明细证据才能进入填写阶段。
                        plan.rejected.add(label)
                        plan.route.pop()
                        plan.memory = []
                        continue
                data.update(verified_destination=destination, menu_path=plan.route, menu_memory=plan.status,
                            menu_topic=target, bsk_tab=tab, bsk_context=state["context_id"])
                return view
            previous = {}
            old_menu = menu_items(snapshot)
            for delay in EARLY_POLLS + (POLL_SECONDS,) * CHANGE_POLLS:
                await asyncio.sleep(delay)
                state, text = await observe(client, sid, home)
                check_menu(state, text, tab)
                current = menu_items(text)
                changed = current != old_menu or state["state"]["url"] != old_url
                if current and current == previous and not _BUSY.search(text) and (
                    changed or plan.next_visible(current)
                ):
                    break
                previous = current
    raise ApplicationError("BSK_MENU", "已达到菜单探索步数上限。", 409)
