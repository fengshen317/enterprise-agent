"""将 BrowserSkill 的实际观察和提取回执转换为受限的问答数据。"""

import asyncio
import json
import re
from typing import Any, Literal
from urllib.parse import urlsplit

from mcp import ClientSession

from app.core.errors import ApplicationError
from app.schemas.browser import BrowserSnapshot, page_origin, page_url
from app.schemas.browser_task import (
    MAX_OVERVIEW_HEADER_TEXT,
    MAX_OVERVIEW_TABLES,
    MAX_OVERVIEW_TEXT,
    BrowserFilterOption,
    BrowserPageAction,
    BrowserPageControl,
    BrowserPageOverview,
    BrowserTaskResult,
    BrowserWorkflowState,
    BrowserWorkflowTable,
)
from app.services.browserskill import invoke

_NODE = re.compile(r'^\s*(@e\d+) (\w+) "((?:[^"\\]|\\.)*)"(.*)$')
_LOGIN_ROUTE = re.compile(r"(?:^|/)(?:log-?in|sign-?in)(?:\.(?:html?|aspx?|php))?/?$", re.I)
_LOGIN_CONTROL = re.compile(
    r'^\s*(?:@e\d+ )?(textbox|password|button|dialog|alertdialog|form)(?: "((?:[^"\\]|\\.)*)")?(?= |$)(.*)$'
)
_LOGIN_LABEL = re.compile(r"(?:请先|扫码|立即|账号|密码|用户)?登\s*录|sign\s*in|log\s*in", re.I)
_IDENTITY = re.compile(r"账号|帐号|用户名|手机号|验证码|user\s*name|e-?mail|phone|one.time code", re.I)
_OPTION = re.compile(r'(?:^| \| )(?:(\S+?)=)?"((?:[^"\\]|\\.)*)"\*?')
_PRIVATE = re.compile(r"密码|验证码|令牌|口令|登录|银行卡|身份证|密钥|password|otp|token|secret", re.I)
_BLOCKED = re.compile(r"删除|清空|审批|提交|支付|保存|发布|发送|转账|下单|delete|submit|save|pay|send", re.I)
_QUERY = re.compile(r"^(查询|筛选|搜索|展开|收起|下一页|上一页|next( page)?|previous( page)?|search|filter)$", re.I)
_INPUT = {"textbox", "searchbox", "spinbutton", "date", "datetime", "time"}
_CLICK = {"button", "tab", "menuitem", "radio", "option", "treeitem", "combobox", "link"}
_BUSY = re.compile(r'加载中|正在查询|请稍候|loading\b|\[busy\]', re.I)
_LOADING_GROUP = re.compile(
    r'^( *)group *\n\1  @e\d+ button "[^"\n]+" *\n\1  StaticText "(?:Loading|加载中)[.…]*" *$', re.M | re.I,
)
DATE_FIELDS = {"请选择日期", "选择日期", "日期", "查询日期", "报表日期", "统计日期", "业务日期", "日期选择"}
SEARCH_ACTIONS = {"查询", "搜索", "search", "筛选", "filter"}
_WINDOW_FIELDS = {"开始时间", "结束时间", "开始日期", "结束日期"}
_RANGE_LABEL = re.compile(r'^\s*LabelText "(检验日期|业务日期|查询日期|统计日期|发生日期|日期)[：:]?"$')
_DATE_VALUE = re.compile(r' ="(\d{4}-\d\d-\d\d(?: \d\d:\d\d(?::\d\d)?)?)"')
MAX_TABLE_CHARS = 20000
MAX_ROWS = 100
MAX_CONTROLS = 80
MAX_TABLES = 4
MAX_CELLS = 20
MAX_CELL_LENGTH = 100
QUALITY_COLUMNS = frozenset({
    "检验类型", "检验单号", "检验日期", "班次", "车间", "产线", "设备", "工序", "产品型号", "检验项目",
    "检验结果", "异常代码", "完成检验时间",
})
SETTLE_SECONDS = 0.35
# 前几次尽早检查真实回执，后续恢复原轮询间隔，慢页面仍享有原等待预算。
EARLY_POLLS = (0.06, 0.12, 0.24)
UNPAGED_READY_FRAMES = 4
STABLE_ATTEMPTS = 10
INITIAL_ATTEMPTS = 30


PICKERS = {
    "告警状态", "状态", "是否解除", "设备类型", "设备状况", "分层审核", "所属产线", "设备", "类型",
    "车间", "产线", "班次", "工序", "类别", "区域", "部门", "地区", "组织", "工厂", "仓库", "产品类型",
}
PICKER_ALIASES = {"车间/产线": "所属产线"}
JUMP = "跳转页码"
PAGE_SIZE = "每页条数"
BATCH_SIZE = 50
PAGER_PATTERN = re.compile(
    r'(?m)^\s*StaticText "共\s*(\d{1,10})\s*条"\s+'
    r'@e\d+ textbox "请选择" \[readonly\] \[filled\][^\n]* ="(\d{1,4})条/页"\s+'
    r'@e\d+ button(?: \[disabled\])?\s+@e\d+ button "(\d{1,10}(?: \d{1,10}){0,20})"\s+'
    r'(@e\d+) button( \[disabled\])?\s+(@e\d+) spinbutton "(\d{1,10})" ="\7"\s+'
    r'(?:StaticText "\7"\s+)?StaticText "前往"'
)


def pagination(vom: str) -> dict[str, Any]:
    """只在唯一且完整的数字页码区内推断后一页，不能凭单个无名按钮猜测。"""
    matches = list(PAGER_PATTERN.finditer(vom))
    if len(matches) != 1:
        return {}
    total, size, labels, ref, disabled, jump, number = matches[0].groups()
    if not int(size):
        return {}
    last = max(1, (int(total) + int(size) - 1) // int(size))
    numbers = list(map(int, labels.split()))
    if numbers != sorted(set(numbers)) or numbers[0] != 1 or numbers[-1] != last or int(number) not in numbers:
        return {}
    selector = re.search(r'(@e\d+) textbox "请选择"', matches[0][0])
    return {"total": int(total), "size": int(size), "number": int(number), "last": last,
            "selector": selector[1] if selector else "",
            "jump": jump, "next": ref if not disabled and int(number) < last else ""}


def picker_name(label: str) -> str:
    """归一化下拉提示中的字段名，保留控件的原始标签用于实际点击。"""
    field = label.removeprefix("请选择")
    return PICKER_ALIASES.get(field, field)


def range_fields(vom: str) -> dict[str, dict[str, str]]:
    """只配对同一标签下相邻的起止框，避免把另一组完成时间误当业务日期。"""
    label = ""
    fields: dict[str, dict[str, str]] = {}
    pending: dict[str, str] = {}
    for line in vom.splitlines():
        if "LabelText " in line:
            match = _RANGE_LABEL.fullmatch(line)
            label = match[1] if match else ""
            pending = {}
        node = _NODE.fullmatch(line)
        if not node or node[3] not in _WINDOW_FIELDS or node[2] not in _INPUT or "readonly" in node[4]:
            if node:
                pending = {}
                label = ""
            continue
        key = "start" if node[3].startswith("开始") else "end"
        value = _DATE_VALUE.search(node[4])
        if "disabled" in node[4] or _PRIVATE.search(node[4]) or ("[filled]" in node[4] and not value):
            pending = {}
            label = ""
            continue
        if key == "start":
            pending = {"label": label, "start": node[1], "from": value[1] if value else ""}
        elif pending:
            fields[pending["start"]] = {**pending, "end": node[1], "to": value[1] if value else ""}
            pending = {}
            label = ""
    return fields


def page_signals(vom: str) -> dict[str, Any]:
    """仅回传白名单日期，重复且矛盾的同名回显不能作为筛选依据。"""
    dates: dict[str, set[str]] = {}
    selections: dict[str, str] = {}
    choices: dict[str, str] = {}
    menus: dict[str, str] = {}
    list_depth: int | None = None
    buttons = {m[3] for line in vom.splitlines() if (m := _NODE.fullmatch(line)) and m[2] == "button"}
    years, months = set(), set()
    days: list[str] = []
    calendar_open = False
    for line in vom.splitlines():
        depth = len(line) - len(line.lstrip())
        if list_depth is not None and depth <= list_depth:
            list_depth = None
        if line.strip() in {"list", "listbox", "tree"}:
            list_depth = depth
        match = _NODE.fullmatch(line)
        if not match:
            continue
        ref, role, name, info = match.groups()
        field = picker_name(name)
        if list_depth is not None and role in {"menuitem", "treeitem", "option"} and "[expanded]" not in info:
            if not _PRIVATE.search(name) and not _BLOCKED.search(name):
                menus[ref] = name
        if role in {"textbox", "combobox"} and name.startswith("请选择") and field in PICKERS and "[readonly]" in info:
            selected = re.search(r' ="([^"]{1,100})"', info)
            selections[field] = selected[1] if selected and not _PRIVATE.search(selected[1]) else ""
        if role == "button" and (items := re.search(r"\[ctx: ([^]]+)\]", info)):
            labels = items[1].split()
            if len(labels) >= 2 and name in labels and items[1] in buttons and not _BLOCKED.search(name):
                choices[ref] = name
        if name in DATE_FIELDS | _WINDOW_FIELDS and role.lower() in _INPUT and not _PRIVATE.search(info):
            if value := _DATE_VALUE.search(info):
                dates.setdefault(name, set()).add(value[1])
        if role.lower() != "button":
            continue
        if name in {"前一年", "上个月", "下个月", "后一年"}:
            calendar_open = True
        elif year := re.fullmatch(r"(\d{4})\s*年", name):
            years.add(year[1])
        elif month := re.fullmatch(r"(0?[1-9]|1[0-2])\s*月", name):
            months.add(month[1].zfill(2))
        elif calendar_open and re.fullmatch(r"(?:[1-9]|[12]\d|3[01])", name):
            days.append(ref)
        elif days:
            calendar_open = False
    calendar = ""
    if days:
        calendar = f"{next(iter(years))}-{next(iter(months))}" if len(years) == len(months) == 1 else "unknown"
    return {"dates": {key: next(iter(items)) for key, items in dates.items() if len(items) == 1},
            "windows": range_fields(vom), "calendar": calendar, "days": days[:90], "pager": pagination(vom),
            "selections": selections, "choices": choices, "menus": menus}


def controls(vom: str) -> list[BrowserPageControl]:
    """保留区域名和引用编号用于消歧，排除隐私控件、已有输入值及高风险动作。"""
    area = ""
    result: list[BrowserPageControl] = []
    scores: list[int] = []
    signals = page_signals(vom)
    day_refs = set(signals["days"])
    next_ref = signals["pager"].get("next")
    if selector := signals["pager"].get("selector"):
        result.append(BrowserPageControl(kind="click", label=f"{selector} {PAGE_SIZE}"))
        scores.append(0)
    if jump := signals["pager"].get("jump"):
        result.append(BrowserPageControl(kind="filter", label=f"{jump} {JUMP}"))
        scores.append(0)
    if next_ref:
        result.append(BrowserPageControl(kind="click", label=f"{next_ref} 下一页"))
        scores.append(0)
    seen_days: set[str] = set()
    dialog_depth = None
    for line in vom.splitlines():
        depth = len(line) - len(line.lstrip())
        if dialog_depth is not None and depth <= dialog_depth:
            dialog_depth = None
        if re.match(r"^\s*(?:@\w+ )?(?:dialog|listbox|menu)\b", line):
            dialog_depth = depth
        if section := re.match(r'^\s*heading "([^"]+)"', line):
            area = section[1][:22]
        match = _NODE.fullmatch(line)
        if not match:
            continue
        ref, role, name, info = match.groups()
        role = role.lower()
        if not name or _PRIVATE.search(name) or _BLOCKED.search(name) or "disabled" in info:
            continue
        if "readonly" in info:
            if role not in {"textbox", "combobox"} or not name.startswith("请选择") or picker_name(name) not in PICKERS:
                continue
            role = "button"
        if role not in _INPUT | _CLICK or ref == jump:
            continue
        options = None
        if role == "combobox" and "[options: " in info:
            items = info.split("[options: ", 1)[1].split("]", 1)[0]
            options = [
                BrowserFilterOption(label=label, value=value.strip('"') or label)
                for value, label in _OPTION.findall(items)[:40] if len(label) <= 100 and len(value) <= 100
            ] or None
        # 区域分隔符由服务端生成，网页不能通过给按钮追加说明冒充自动执行的查询。
        name = name.replace(" · ", "・")
        label = f"{ref} {name[:65]}" + (f" · {area}" if area else "")
        kind: Literal["filter", "click"] = "filter" if role in _INPUT or options else "click"
        result.append(BrowserPageControl(kind=kind, label=label[:100], options=options))
        if (_QUERY.fullmatch(name) or name in DATE_FIELDS | _WINDOW_FIELDS or name.startswith("请选择")
                or ref in signals["choices"] or ref in signals["menus"]):
            scores.append(0)
        elif ref in day_refs:
            scores.append(4 if name in seen_days else 1)
            seen_days.add(name)
        elif kind == "filter" or dialog_depth is not None or role == "option":
            scores.append(2)
        else:
            scores.append(5 if "[ctx:" in info else 3)
    if len(result) > MAX_CONTROLS:
        # 按优先级保留，按原相对顺序展示，避免同名按钮脱离所在区域。
        keep = sorted(range(len(scores)), key=scores.__getitem__)[:MAX_CONTROLS]
        return [result[i] for i in sorted(keep)]
    return result


def confirmation(action: BrowserPageAction | None) -> str:
    """查询和翻页沿用原自动路径，其他点击和真实输入必须经当前任务卡授权。"""
    if not action:
        return ""
    if action.kind == "filter":
        return f"填写 {action.label} 为「{action.value}」。页面可能自动保存。"
    if _QUERY.fullmatch(action.label.partition(" ")[2].partition(" · ")[0]):
        return ""
    return f"点击 {action.label}。请确认目标及操作影响。"


def verify_page(url: str, target: str) -> None:
    """跨站登录或意外跳转不得带回新站内容。"""
    if page_origin(page_url(url)) != page_origin(target):
        raise ApplicationError("BSK_NAVIGATION", "页面已跨站，请在本机返回原站点后继续。", 409)


def login_reason(url: str, text: str) -> str:
    """只根据登录路由与可识别的控件暂停，正文、链接上下文和输入值不能证明需要登录。"""
    parts = urlsplit(url)
    route = parts.fragment.removeprefix("!").partition("?")[0]
    if _LOGIN_ROUTE.search(parts.path) or (route.startswith("/") and _LOGIN_ROUTE.search(route)):
        return "当前仍是登录页"

    identity = login_button = False
    for line in text.splitlines():
        match = _LOGIN_CONTROL.fullmatch(line)
        if not match:
            continue
        role, label, info = match.groups()
        label = (label or "").strip()
        if role in {"textbox", "password"}:
            if "[readonly]" in info or "[disabled]" in info:
                continue
            # BrowserSkill 0.7.1 可能只提供 textbox 和占位符，不保留 HTML 的 type。
            metadata = info.partition(" [ctx:")[0].partition(' ="')[0]
            placeholder = re.search(r' placeholder="([^"]*)"', metadata)
            field = label + " " + (placeholder[1] if placeholder else "")
            if (role == "password" or "[password]" in metadata or 'type="password"' in metadata
                    or re.search(r"密码|口令|\bpassword\b", field, re.I)):
                return "检测到密码输入框"
            identity |= bool(_IDENTITY.search(field))
        elif _LOGIN_LABEL.fullmatch(label):
            if role != "button":
                return "检测到登录表单或弹窗"
            login_button = True
    if identity and login_button:
        return "检测到账号输入框和登录按钮"
    return ""


def require_readable_page(url: str, text: str) -> None:
    """登录阻塞时只回传原因，不回传任何输入内容。"""
    if reason := login_reason(url, text):
        raise ApplicationError("BSK_LOGIN", f"{reason}，请在 BrowserSkill 原任务窗口完成登录后继续。", 409)


async def observe(client: ClientSession, sid: str, target: str) -> tuple[dict[str, Any], str]:
    """每次操作前重新核对当前文档和任务标签页。"""
    # 单框架页面变动时可能只返回 delta，重新读取整帧，不重放动作。
    for _ in range(3):
        state, text = await invoke(client, "session", "sync", session=sid, settle=True)
        verify_page(state["state"]["url"], target)
        if text.startswith("@vom "):
            return state, text
        if state.get("kind") != "delta":
            break
    raise ApplicationError("BSK_BUSY", "暂时无法读取页面，请等加载完成后重试。", 409)


async def interact(
    client: ClientSession, sid: str, state: dict[str, Any], vom: str, action: BrowserPageAction, *, jump: bool = False,
) -> None:
    """只允许上一帧和当前帧均能确认的引用，拒绝模型提供选择器和脚本。"""
    matches = [item for item in controls(vom) if item.kind == action.kind and item.label == action.label]
    if len(matches) != 1:
        raise ApplicationError("BSK_STALE", "控件已改变，请重新观察。", 409)
    field = matches[0]
    ref = field.label.split(" ", 1)[0]
    params: dict[str, Any] = {"ref": ref}
    date_pair = next((w for w in range_fields(vom).values()
                      if w["end"] == ref and w["label"] and w["from"]
                      and f'button "-" [ctx: {w["label"]}： -]' in vom), None)
    if jump:
        pager = pagination(vom)
        if (ref != pager.get("jump") or field.label != f"{ref} {JUMP}" or not action.value
                or not re.fullmatch("[0-9]{1,8}", action.value) or not 1 <= int(action.value) <= pager["last"]):
            raise ApplicationError("BSK_STALE", "跳页输入框或页码已失效。", 409)
    method = "click"
    if field.options:
        values = [o.value for o in field.options if action.value in (o.label, o.value)]
        if len(values) != 1:
            raise ApplicationError("BSK_STALE", "选项已改变，请重新观察。", 409)
        method = "select"
        params["values"] = values
    elif action.kind == "filter":
        method = "fill"
        params["value"] = action.value
    result, _ = await invoke(client, "interact", method, session=sid, context=state["context_id"], params=params)
    if (method == "fill" and result.get("actual_value") != action.value) or (
        method == "select" and result.get("selected_values") != params["values"]
    ):
        raise ApplicationError("BSK_UNCONFIRMED", "实际输入与预期不一致，请人工核对。", 409)
    if date_pair and method == "fill" and re.fullmatch(r"\d{4}-\d\d-\d\d", action.value or ""):
        # 双框日期组件输入后还要确认编辑，回车只交给已复核的原日期范围控件。
        current, text = await observe(client, sid, state["state"]["url"])
        if (current["context_id"] != state["context_id"] or current["tab_id"] != state["tab_id"]
                or current["state"]["url"] != state["state"]["url"]
                or range_fields(text).get(date_pair["start"]) != {**date_pair, "to": action.value}):
            raise ApplicationError("BSK_UNCONFIRMED", "日期区间未稳定，未发送回车。", 409)
        await invoke(client, "interact", "press", session=sid, context=state["context_id"],
                     params={"ref": ref, "key": "Enter"})
    if jump:
        current, text = await observe(client, sid, state["state"]["url"])
        if (current["context_id"] != state["context_id"] or current["tab_id"] != state["tab_id"]
                or current["state"]["url"] != state["state"]["url"] or pagination(text).get("jump") != ref):
            raise ApplicationError("BSK_UNCONFIRMED", "输入页码后页面发生变化，未发送回车。", 409)
        await invoke(client, "interact", "press", session=sid, context=state["context_id"],
                     params={"ref": ref, "key": "Enter"})


def picker_ready(
    text: str, previous: dict[str, Any], selection: str,
) -> bool:
    """下拉须看见新选项，选择后须看到新值或下一级菜单，不能靠弹层消失判断成功。"""
    signals = page_signals(text)
    if not selection:
        return any(signals[key] and signals[key] != previous[key] for key in ("menus", "choices"))
    for key, value in signals["selections"].items():
        if value != previous["selections"].get(key) and value.split("/")[-1].strip() == selection:
            return True
    return bool(signals["menus"] and signals["menus"] != previous["menus"])


def _partial_overview_ready(text: str) -> bool:
    """只允许独立按钮组保留加载占位，正文区必须已有标题和可读内容。"""
    body = _LOADING_GROUP.sub("", text)
    if body == text or _BUSY.search(body):
        return False
    main_depth = None
    heading = False
    for line in body.splitlines():
        if not line.strip():
            continue
        depth = len(line) - len(line.lstrip())
        if main_depth is None:
            if line.strip() == "main":
                main_depth = depth
        elif depth <= main_depth:
            break
        elif line.lstrip().startswith('heading "'):
            heading = True
        elif heading and line.lstrip().startswith('StaticText "') and not _PRIVATE.search(line):
            return True
    return False


async def settle(
    client: ClientSession, sid: str, url: str, before: str = "", *, initial_query: bool = False,
    departed: str = "", expected_page: int | None = None, dropdown: bool = False, selection: str = "",
    previous_total: int | None = None, overview: bool = False, wait_initial_rows: bool = False,
) -> tuple[dict[str, Any], str]:
    """在可核实回执的步骤提前观察，只有同一文档的两次稳定快照才可用于后续动作。"""
    last = ""
    last_document = None
    consecutive = 0
    picker = page_signals(before) if dropdown or selection else None
    early = EARLY_POLLS if departed or picker or expected_page is not None or previous_total is not None else ()
    # 明细查询与翻页可能等待慢接口，多留观察时间，但不延长单步总超时。
    waiting_for_data = previous_total is not None or expected_page is not None
    attempts = INITIAL_ATTEMPTS if initial_query or waiting_for_data else STABLE_ATTEMPTS
    for attempt, delay in enumerate(early + (SETTLE_SECONDS,) * attempts):
        await asyncio.sleep(min(delay, SETTLE_SECONDS))
        state, text = await observe(client, sid, url)
        current_url = state.get("state", {}).get("url")
        document = (state.get("tab_id"), state.get("context_id"), current_url)
        consecutive = consecutive + 1 if last == text and document == last_document else 1
        last, last_document = text, document
        if consecutive == 2:
            require_readable_page(current_url or url, text)
        if consecutive >= 2 and text != before:
            if _BUSY.search(text) and not (
                overview and consecutive >= UNPAGED_READY_FRAMES and _partial_overview_ready(text)
            ):
                continue
            if previous_total is not None and attempt < len(early):
                # 表单或焦点变化不能证明新数据已加载。仅对总数明确变化的非空第一页提前取数。
                pager = pagination(text)
                if pager.get("number") != 1 or not pager["total"] or pager["total"] == previous_total:
                    continue
            if expected_page is not None and pagination(text).get("number") != expected_page:
                continue
            if picker and not picker_ready(text, picker, selection):
                continue
            # 报表壳可能连续多帧不变。只再次观察，不重新导航或重复点击。
            if initial_query:
                if departed and current_url == departed:
                    continue
                # 有些检验列表先显示零条的占位分页，再返回默认数据。避免在两者之间规划筛选。
                if (wait_initial_rows and re.search(r'StaticText "共\s*0\s*条"', text)
                        and attempt < attempts - 1):
                    continue
                # SPA 的查询栏会早于默认数据渲染。分页器未出现时多看两帧，兼容确实没有分页的表格。
                if departed and consecutive < UNPAGED_READY_FRAMES and not pagination(text):
                    continue
                if not any(c.kind == "click" and c.label.partition(" ")[2].partition(" · ")[0].lower() in SEARCH_ACTIONS
                           for c in controls(text)):
                    continue
            return state, text
    if initial_query:
        raise ApplicationError("BSK_BUSY", "等待后仍未发现查询控件，请核对页面是否已加载或需要登录。", 409)
    if before and last == before:
        raise ApplicationError("BSK_UNCONFIRMED", "未观察到查询结果变化，请核对页面。", 409)
    raise ApplicationError("BSK_BUSY", "页面仍在变化，请核对筛选状态后重新读取。", 409)


async def discover(client: ClientSession, sid: str, target: str) -> list[dict[str, Any]]:
    """按同源表格元数据选择候选目标，避免在跨站框架上执行取数。"""
    info, _ = await invoke(client, "inspect", "extract", session=sid, extract_action="discover")
    verify_page(info["source"]["page_url"], target)
    return [
        item for item in info["targets"]
        if item["kind"] == "table" and item["columns"] and item["frame_url"].startswith(("http://", "https://"))
        and page_origin(item["frame_url"]) == page_origin(target)
    ]


async def extract(
    client: ClientSession, sid: str, target: str, focus: list[str], *, exact: bool = False,
    projection: frozenset[str] | None = None,
) -> list[BrowserWorkflowTable]:
    """按发现的表格 ID 读取已加载数据，不将分页或虚拟列表声明为全量。"""
    matches = [
        item for item in await discover(client, sid, target)
        if not focus or any((word == col if exact else word in col) for word in focus for col in item["columns"])
    ]
    if exact and len(matches) != 1:
        raise ApplicationError("BSK_COLUMNS", "不能唯一确定目标表格，未合并数据。", 409)
    tables: list[BrowserWorkflowTable] = []
    budget = MAX_TABLE_CHARS
    for item in matches[:MAX_TABLES]:
        verify_page(item["frame_url"], target)
        data, _ = await invoke(
            client, "inspect", "extract", session=sid, extract_action="table",
            target_id=item["target_id"], max_rows=MAX_ROWS,
        )
        verify_page(data["source"]["page_url"], target)
        verify_page(data["source"]["frame_url"], target)
        cols = data["columns"]
        if projection is not None:
            # 明细统计不需要人员、附件或自由文本，避免无关长文本截断整页。
            cols = [col for col in cols if col["name"] in projection]
        if not cols or len(cols) > MAX_CELLS or any(not col["name"] or len(col["name"]) > 100 for col in cols):
            continue
        truncated = bool(data["coverage"]["truncated"])
        rows = []
        for row in data["rows"]:
            cells = [str(row[col["key"]]) if row[col["key"]] is not None else "" for col in cols]
            budget -= sum(map(len, cells))
            if budget < 0 or any(len(cell) > MAX_CELL_LENGTH for cell in cells):
                truncated = True
                break
            rows.append(cells)
        tables.append(BrowserWorkflowTable(columns=[col["name"] for col in cols], rows=rows, truncated=truncated))
    return tables


async def result_for(
    client: ClientSession, sid: str, payload: dict[str, Any], state: dict[str, Any], text: str,
) -> BrowserTaskResult:
    """按用户要求区分概览、指定列和带操作上下文的多步读取。"""
    url = page_url(state["state"]["url"], redact=True)
    title = state["state"]["title"][:240]
    operation = payload["operation"]
    if operation == "overview":
        text, pending_groups = _LOADING_GROUP.subn("", text)
        lines: list[str] = []
        omit_depth = None
        for line in text.splitlines():
            depth = len(line) - len(line.lstrip())
            if omit_depth is not None and depth > omit_depth:
                continue
            omit_depth = depth if re.match(r"^\s*(?:table|grid|Iframe|row)\b", line) else None
            match = re.match(r'^\s*(?:StaticText|heading|paragraph) ("(?:[^"\\]|\\.)*")', line)
            if match and not _PRIVATE.search(line):
                lines.append(json.loads(match[1]))
        content = "\n".join(lines)
        headers: list[list[str]] = []
        budget = MAX_OVERVIEW_HEADER_TEXT
        truncated = bool(
            pending_groups or len(content) > MAX_OVERVIEW_TEXT or state.get("observation", {}).get("truncated")
        )
        for item in await discover(client, sid, url):
            columns = item["columns"]
            if len(headers) >= MAX_OVERVIEW_TABLES or len(columns) > MAX_CELLS or any(
                not column.strip() or len(column) > 80 for column in columns
            ) or sum(map(len, columns)) > budget:
                truncated = True
                continue
            headers.append(columns)
            budget -= sum(map(len, columns))
        return BrowserPageOverview(
            url=url, title=title, text=content[:MAX_OVERVIEW_TEXT], table_headers=headers, truncated=truncated,
        )
    if operation == "workflow":
        payload["page_signals"] = page_signals(text)
        if payload.get("agent_phase") in {
            "observe", "filter", "calendar", "dropdown", "option", "locate", "size_open", "size_select",
        }:
            # 查询前仅发现表头，防止默认筛选结果被当作目标日期的业务数据。
            targets = await discover(client, sid, url)
            headers = [[c for c in item["columns"] if c] for item in targets if any(item["columns"])
                       and 0 < len(item["columns"]) <= MAX_CELLS
                       and all(isinstance(c, str) and len(c) <= MAX_CELL_LENGTH for c in item["columns"])]
            return BrowserWorkflowState(url=url, title=title, controls=controls(text), tables=[],
                                        available_headers=headers[:12])
    tables = await extract(
        client, sid, url, payload["table_focus"], exact=bool(payload.get("agent_phase")),
        projection=QUALITY_COLUMNS if payload.get("quality_query") else None,
    )
    if operation == "read":
        names = payload["columns"]
        matching = [t for t in tables if all(t.columns.count(name) == 1 for name in names)]
        if len(matching) != 1 or matching[0].truncated:
            raise ApplicationError("BSK_COLUMNS", "未找到唯一完整的指定列表格，请检查页面及列名。", 409)
        table = matching[0]
        indices = [table.columns.index(name) for name in names]
        return BrowserSnapshot(url=url, title=title, columns=names, rows=[[r[i] for i in indices] for r in table.rows])
    return BrowserWorkflowState(
        url=url, title=title, controls=controls(text), tables=tables,
        available_headers=[t.columns for t in tables],
    )
