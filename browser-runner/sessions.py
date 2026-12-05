"""管理固定站点上的独立 Chromium 会话。"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import sys
import time
from base64 import b64decode
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, Literal, TypedDict, TypeVar, cast
from urllib.parse import SplitResult, quote, urlsplit, urlunsplit
from uuid import UUID

from playwright.async_api import (
    Browser,
    BrowserContext,
    BrowserType,
    CDPSession,
    Error,
    Frame,
    Page,
    ProxySettings,
    Request,
    Response,
    Route,
    StorageState,
    ViewportSize,
    WebSocketRoute,
)
from playwright.async_api import (
    TimeoutError as PlaywrightTimeoutError,
)

from egress import Origin

if TYPE_CHECKING:
    from playwright._impl._api_structures import SetCookieParam

_VIEWPORT: ViewportSize = {"width": 1280, "height": 800}
_ACTION_TIMEOUT = 7.5
_FRAME_TIMEOUT = 0.85
_FRAME_JPEG_QUALITY = 65
_START_TIMEOUT = 8
_CLOSE_TIMEOUT = 3
_LOCK_TIMEOUT = 2
_PAGE_READY_TIMEOUT_MS = 2500
_MAX_COLUMNS = 20
_MAX_ROWS = 100
_MAX_CELL_CHARS = 500
_MAX_TOTAL_CHARS = 20_000
_MAX_INPUT_CHARS = 2_000
_MAX_COLUMN_CHARS = 200
_OVERVIEW_LIMITS = {
    "urlCharacters": 2_048,
    "titleCharacters": 240,
    "textCharacters": 8_000,
    "tables": 10,
    "headersPerTable": 20,
    "headerCharacters": 80,
    "totalHeaderCharacters": 4_000,
}
_TARGET_UNAVAILABLE = "试点页面未停留在任务初始地址"
_OVERVIEW_ERRORS = {
    "login_required": ("请先登录试点站点并打开指定页面", 409),
    "target_unavailable": (_TARGET_UNAVAILABLE, 409),
    "overview_url_limit": ("页面地址超出概览长度限制", 422),
}
_URL_SAFE = "/?:%#[]@!$&'()*+,;=-._~"
_PERCENT_ESCAPE = re.compile(r"%[0-9a-fA-F]{2}")
_MAX_PREVIEW_FIELDS = 20
_MAX_PREVIEW_VALUE_CHARS = 2_000
_MAX_PREVIEW_TOTAL_CHARS = 20_000
_MAX_PREVIEW_OPTIONS = 1_000
_UNSAFE_PREVIEW_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]")
_PREVIEW_CONTROLS = "input, textarea, select"
_PREVIEW_ROLES: tuple[Literal["textbox", "searchbox", "combobox", "listbox"], ...] = (
    "textbox",
    "searchbox",
    "combobox",
    "listbox",
)
_SLOT_KEY = "ea-session-slot"
_SLOT_FORMAT = re.compile(r"[0-9a-f]{32}")
_SAFE_ACTIVITIES = {"GET", "HEAD", "OPTIONS"}
_SAFE_KEYS = frozenset(
    {
        "Enter",
        "Tab",
        "Shift+Tab",
        "Backspace",
        "Delete",
        "Escape",
        "Space",
        "ArrowUp",
        "ArrowDown",
        "ArrowLeft",
        "ArrowRight",
        "Home",
        "End",
        "PageUp",
        "PageDown",
        "Control+A",
        "Meta+A",
        "ControlOrMeta+A",
    }
)
_READ_PAGE = Path(__file__).with_name("read_schedule.js").read_text(encoding="utf-8")
_PAGE_STEP_PATH = Path(__file__).with_name("page_step.js")
_BROWSER_USE_WORKER = Path(__file__).with_name("browser_use_worker.py")
_COLLECT_OVERVIEW = (
    Path(__file__).with_name("read_overview.js")
    .read_text(encoding="utf-8")
    .replace("export function collectPageOverview(", "function collectPageOverview(", 1)
)
# 把登录标记与正文放进同一次 DOM 读取，防止认证状态切换时采集另一页内容。
_READ_OVERVIEW = f"""
({{ expectedUrl, limits, accountSelector }}) => {{
    const login = ({_READ_PAGE})({{ columns: null, accountSelector }});
    if (login.error) return login;
    const result = ({_COLLECT_OVERVIEW})(expectedUrl, limits);
    return {{ ...result, account: login.account }};
}}
"""
_INSPECT_FIELD = Path(__file__).with_name("inspect_form_field.js").read_text(encoding="utf-8")
T = TypeVar("T")


class RunnerError(Exception):
    """向内部调用者返回预定义错误，避免泄露 Playwright 的原始异常。"""

    def __init__(self, code: str, detail: str, status: int) -> None:
        """记录可对外返回的固定消息及状态码。"""
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.status = status


class PreviewField(TypedDict):
    """调用方提交并用于展示的字段名称和值。"""

    label: str
    value: str


class PageOverview(TypedDict):
    """经同源与完整地址校验的页面概览。"""

    url: str
    title: str
    text: str
    table_headers: list[list[str]]
    truncated: bool


class SelectOption(TypedDict):
    """从下拉控件读取的单项显示名称和值。"""

    label: str | None
    value: str | None


class ControlMetadata(TypedDict):
    """验证预览所需的控件属性。"""

    index: int
    kind: str
    max_length: int
    options: list[SelectOption]


def _preview_fields(requested: object) -> list[PreviewField]:
    """验证整个预览请求，保留字段顺序和原始值。"""
    error = RunnerError("invalid_fields", "请提供 1 至 20 个名称唯一且长度符合限制的表单字段", 422)
    if not isinstance(requested, list) or not 1 <= len(requested) <= _MAX_PREVIEW_FIELDS:
        raise error
    fields: list[PreviewField] = []
    labels: set[str] = set()
    total_chars = 0
    for item in requested:
        if not isinstance(item, dict) or set(item) != {"label", "value"}:
            raise error
        label, value = item["label"], item["value"]
        if (
            not isinstance(label, str)
            or not 1 <= len(label) <= _MAX_COLUMN_CHARS
            or not isinstance(value, str)
            or len(value) > _MAX_PREVIEW_VALUE_CHARS
            or _UNSAFE_PREVIEW_CHARS.search(label + value)
        ):
            raise error
        normalized_label = " ".join(label.split())
        total_chars += len(label) + len(value)
        if not normalized_label or normalized_label in labels or total_chars > _MAX_PREVIEW_TOTAL_CHARS:
            raise error
        labels.add(normalized_label)
        fields.append({"label": label, "value": value})
    return fields


def _value_matches_control(value: str, control: ControlMetadata) -> bool:
    """用只读控件属性验证文本和下拉项能否用于预览。"""
    kind = control["kind"]
    if kind == "select":
        return sum(value in (item["label"], item["value"]) for item in control["options"]) == 1
    if kind != "textarea" and "\n" in value:
        return False
    if kind in {"email", "url"} and value != value.strip(" \t"):
        return False
    # HTML maxlength 以 UTF-16 代码单元计数，需计入成对的代理代码单元。
    limit = control["max_length"]
    return limit < 0 or len(value.encode("utf-16-le")) // 2 <= limit


def _overview_location(url: SplitResult) -> tuple[str, str, str]:
    """按后端任务地址的规则统一浏览器百分号编码，保留路径、查询和片段。"""
    path, query, fragment = (
        _PERCENT_ESCAPE.sub(lambda match: match.group().upper(), quote(part, safe=_URL_SAFE))
        for part in (url.path or "/", url.query, url.fragment)
    )
    return path, query, fragment


@dataclass(frozen=True, slots=True)
class Settings:
    """由部署方配置的固定站点、授权和资源限制。"""

    origin: Origin
    token: str = field(repr=False)
    account_selector: str = "[data-sequence-account]"
    login_path: str = "/api/auth/login"
    login_page: str = "/login"
    login_success_path: str = ""
    query_post_paths: frozenset[str] = frozenset()
    max_sessions: int = 4
    idle_seconds: float = 900
    executable_path: str | None = None
    chromium_sandbox: bool = True
    browser_use_enabled: bool = False

    @classmethod
    def from_environment(cls) -> Settings:
        """解析运行器环境变量并拒绝空的关键配置。"""
        token = os.environ.get("BROWSER_RUNNER_TOKEN", "")
        if not token or any(not 33 <= ord(character) <= 126 for character in token):
            raise ValueError("需要配置有效的 BROWSER_RUNNER_TOKEN")
        origin = Origin.from_setting(os.environ.get("BROWSER_ALLOWED_ORIGIN", ""))
        login_path = os.environ.get("BROWSER_LOGIN_PATH", "/api/auth/login")
        login_page = os.environ.get("BROWSER_LOGIN_PAGE", "/login")
        login_success_path = os.environ.get("BROWSER_LOGIN_SUCCESS_PATH", "")
        query_post_paths = frozenset(
            value.strip() for value in os.environ.get("BROWSER_QUERY_POST_PATHS", "").split(",") if value.strip()
        )
        login_url = urlsplit(login_page)
        if login_url.scheme or login_url.netloc or login_url.query or (
            login_url.fragment and (not login_url.fragment.startswith("/") or login_url.fragment.startswith("//"))
        ):
            raise ValueError("BROWSER_LOGIN_PAGE 需要为同源绝对路径或应用的哈希路由")
        for path in (login_path, login_url.path, login_success_path or login_path, *query_post_paths):
            if not path.startswith("/") or path.startswith("//") or any(character in path for character in "?#\\%"):
                raise ValueError("浏览器的登录相关地址需要配置为同源绝对路径")
        account_selector = os.environ.get("BROWSER_ACCOUNT_SELECTOR", "[data-sequence-account]")
        max_sessions = int(os.environ.get("BROWSER_MAX_SESSIONS", "4"))
        idle_seconds = int(os.environ.get("BROWSER_IDLE_SECONDS", "900"))
        sandbox = os.environ.get("BROWSER_CHROMIUM_SANDBOX", "1")
        if not account_selector.strip() or not 1 <= max_sessions <= 20 or not 1 <= idle_seconds <= 3600:
            raise ValueError("浏览器选择器、会话数量或空闲时长配置不合法")
        if sandbox not in {"0", "1"}:
            raise ValueError("BROWSER_CHROMIUM_SANDBOX 需要为 0 或 1")
        return cls(
            origin=origin,
            token=token,
            account_selector=account_selector,
            login_path=login_path,
            login_page=login_page,
            login_success_path=login_success_path,
            query_post_paths=query_post_paths,
            max_sessions=max_sessions,
            idle_seconds=idle_seconds,
            executable_path=os.environ.get("BROWSER_CHROMIUM_EXECUTABLE") or None,
            chromium_sandbox=sandbox == "1",
            browser_use_enabled=os.environ.get("BROWSER_USE_ENABLED", "0") == "1",
        )


def _state_for_origin(
    state: object,
    origin: Origin,
) -> tuple[StorageState | None, dict[str, str]]:
    """仅恢复站点 Cookie、同源 LocalStorage 和 Sequence 标签页槽位。"""
    if state is None:
        return None, {}
    if not isinstance(state, dict):
        raise RunnerError("invalid_state", "登录状态格式无效", 422)
    cookies = state.get("cookies")
    origins = state.get("origins")
    session_storage = state.get("session_storage", {})
    if (
        not isinstance(cookies, list)
        or not isinstance(origins, list)
        or not isinstance(session_storage, dict)
        or any(not isinstance(cookie, dict) for cookie in cookies)
        or any(not isinstance(item, dict) for item in origins)
    ):
        raise RunnerError("invalid_state", "登录状态格式无效", 422)
    saved_cookies = []
    for cookie in cookies:
        domain = cookie.get("domain")
        if not isinstance(domain, str):
            continue
        domain = domain.lower()
        if domain == origin.host or (
            domain.startswith(".") and (origin.host == domain[1:] or origin.host.endswith(domain))
        ):
            saved_cookies.append(cookie)
    saved_origins = [
        {"origin": origin.url, "localStorage": item["localStorage"]}
        for item in origins
        if item.get("origin") == origin.url and isinstance(item.get("localStorage"), list)
    ]
    slot = session_storage.get(_SLOT_KEY)
    saved_session = {_SLOT_KEY: slot} if isinstance(slot, str) and _SLOT_FORMAT.fullmatch(slot) else {}
    return cast(StorageState, {"cookies": saved_cookies, "origins": saved_origins}), saved_session


# Playwright 在回调对象上缓存绑定方法的包装器，因此这里保留实例字典。
@dataclass
class Session:
    """每个会话拥有各自的 Chromium 进程和运行锁。"""

    settings: Settings
    browser: Browser | None = None
    persistent_context: BrowserContext | None = None
    profile: TemporaryDirectory[str] | None = None
    browser_use: Any = None
    browser_use_environment: dict[str, str] | None = None
    attaching_browser_use: bool = False
    page: Page | None = None
    frame_cdp: CDPSession | None = None
    target_url: str = ""
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_used: float = field(default_factory=time.monotonic)
    closed: bool = False
    blocked_navigation: bool = False
    main_document_status: int | None = None
    login_response_ok: bool = False
    workflow_receipts: dict[str, Literal["submitted", "applied", "control_changed"]] = field(default_factory=dict)

    async def start(self, chromium: BrowserType, proxy_url: str, url: str, state: object) -> dict[str, str]:
        """启动浏览器，安装出站约束后进入配置的试点站点。"""
        self.target_url = url
        storage_state, session_storage = _state_for_origin(state, self.settings.origin)
        args = [
            "--disable-quic",
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ]
        browser_environment: dict[str, str | float | bool] = {
            key: value for key, value in os.environ.items() if key != "BROWSER_RUNNER_TOKEN"
        }
        proxy: ProxySettings = {"server": proxy_url, "bypass": "<-loopback>"}
        if self.settings.browser_use_enabled:
            self.profile = TemporaryDirectory(prefix="sequence-browser-")
            context = await chromium.launch_persistent_context(
                self.profile.name, executable_path=self.settings.executable_path, headless=True,
                chromium_sandbox=self.settings.chromium_sandbox, proxy=proxy, env=browser_environment,
                args=[*args, "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0"],
                timeout=_START_TIMEOUT * 1000, service_workers="block", accept_downloads=False,
                viewport=_VIEWPORT, device_scale_factor=1,
            )
            self.persistent_context = context
            if storage_state:
                await context.add_cookies(cast("list[SetCookieParam]", storage_state["cookies"]))
                state_js = json.dumps(storage_state["origins"])
                await context.add_init_script(
                    f"for (const state of {state_js}) if (top === self && location.origin === state.origin) "
                    "for (const item of state.localStorage) localStorage.setItem(item.name, item.value);"
                )
        else:
            self.browser = await chromium.launch(
                executable_path=self.settings.executable_path, headless=True,
                chromium_sandbox=self.settings.chromium_sandbox, proxy=proxy, env=browser_environment,
                args=args, timeout=_START_TIMEOUT * 1000,
            )
            context = await self.browser.new_context(
                storage_state=storage_state, service_workers="block", accept_downloads=False,
                viewport=_VIEWPORT, device_scale_factor=1,
            )
        await context.route("**/*", self._route_request)
        await context.route_web_socket("**/*", self._close_websocket)
        context.set_default_timeout(_ACTION_TIMEOUT * 1000)
        if session_storage:
            # 在站点脚本读取标签页槽位前恢复，且只注入到该站点的顶层文档。
            origin_js = json.dumps(self.settings.origin.url)
            slot_key = json.dumps(_SLOT_KEY)
            slot_value = json.dumps(session_storage[_SLOT_KEY])
            await context.add_init_script(
                f"if (top === self && location.origin === {origin_js} && !sessionStorage.getItem({slot_key})) "
                f"sessionStorage.setItem({slot_key}, {slot_value});"
            )
        self.page = context.pages[0] if context.pages else await context.new_page()
        self.page.on("request", self._observe_navigation)
        self.page.on("response", self._observe_response)
        self.page.on("framenavigated", self._check_main_frame)
        context.on("page", self._close_popup)
        await self._navigate(self.page, url)
        return await self.details()

    async def _navigate(self, page: Page, url: str) -> None:
        """导航失败时只返回问题类别，避免暴露浏览器原始错误中的地址。"""
        self.main_document_status = None
        try:
            await page.goto(url, wait_until="domcontentloaded")
        except PlaywrightTimeoutError:
            raise RunnerError("page_load_timeout", "目标页面加载超时", 504) from None
        except Error:
            if self.blocked_navigation:
                raise RunnerError("origin_blocked", "页面跳转到了允许访问的站点之外", 422) from None
            if self.main_document_status == 504:
                raise RunnerError("page_load_timeout", "目标页面加载超时", 504) from None
            raise RunnerError("page_connection_failed", "云浏览器无法连接目标网站", 502) from None

    async def _route_request(self, route: Route) -> None:
        """阻止访问其他站点并只放行配置的登录写请求。"""
        request = route.request
        if not self.settings.origin.allows(request.url):
            self._observe_navigation(request)
            await route.abort("blockedbyclient")
            return
        if request.method in _SAFE_ACTIVITIES:
            await route.continue_()
            return
        request_path = urlsplit(request.url).path
        if request.method != "POST" or (request_path != self.settings.login_path
                                        and request_path not in self.settings.query_post_paths):
            await route.abort("blockedbyclient")
            return
        # 登录接口只预期返回 JSON。跟随 307/308 会把登录正文提交到其他路径。
        try:
            response = await route.fetch(max_redirects=0, timeout=_ACTION_TIMEOUT * 1000)
        except Error:
            await route.abort("failed")
            return
        try:
            if 300 <= response.status < 400:
                await route.abort("blockedbyclient")
            else:
                await route.fulfill(response=response)
        finally:
            await response.dispose()

    def _observe_navigation(self, request: Request) -> None:
        """记录顶层重定向，涵盖 Playwright 路由回调只触发一次的链路。"""
        if self.page is None or not request.is_navigation_request() or self.settings.origin.allows(request.url):
            return
        try:
            if request.frame == self.page.main_frame:
                self.blocked_navigation = True
        except Error:
            # 某些 Chromium 导航请求先于帧创建，此时由代理和帧事件继续校验。
            pass

    def _check_main_frame(self, frame: Frame) -> None:
        """拒绝显示离开站点的顶层文档，包括浏览器内建错误页。"""
        if self.page is not None and frame == self.page.main_frame and not self.settings.origin.allows(frame.url):
            self.blocked_navigation = True

    def _observe_response(self, response: Response) -> None:
        """区分业务页面返回的拒绝访问与需要登录。"""
        request = response.request
        if (request.method == "POST" and self.settings.origin.allows(request.url)
                and urlsplit(request.url).path == self.settings.login_path):
            self.login_response_ok = response.ok
        with suppress(Error):
            if self.page is not None and request.is_navigation_request() and request.frame == self.page.main_frame:
                self.main_document_status = response.status

    @staticmethod
    async def _close_websocket(socket: WebSocketRoute) -> None:
        """禁止打开可双向发送消息的 WebSocket 通道。"""
        await socket.close(code=1008, reason="Read-only browser pilot")

    async def _close_popup(self, page: Page) -> None:
        """只允许操作创建时的主界面，避免登录输入落到另一个窗口。"""
        if self.attaching_browser_use:
            # 1.0 的连接探测会短暂创建空白标签。接管后统一关闭原页之外的标签。
            return
        try:
            await page.close()
        except Error:
            pass

    def active_page(self) -> Page:
        """读取当前主页面，确认页面和会话仍可用。"""
        if self.blocked_navigation:
            raise RunnerError("origin_blocked", "页面跳转到了试点站点之外，请重新打开会话", 422)
        if self.closed or self.page is None or self.page.is_closed():
            raise RunnerError("session_gone", "浏览器会话已结束", 404)
        if not self.settings.origin.allows(self.page.url):
            raise RunnerError("origin_blocked", "页面跳转到了试点站点之外，请重新打开会话", 422)
        return self.page

    async def details(self) -> dict[str, str]:
        """给出页面标题和去除查询串、片段的同源地址。"""
        page = self.active_page()
        title = (await page.title())[:300]
        url = urlsplit(self.active_page().url)
        return {"url": urlunsplit((url.scheme, url.netloc, url.path, "", "")), "title": title}

    async def frame(self) -> tuple[bytes, bool]:
        """从批准页面获取和输入坐标对应的 JPEG。"""
        page = self.active_page()
        # 直接读取合成帧，网页字体或动画未就绪时也能回显，并限制截图占用输入锁的时间。
        async with asyncio.timeout(_FRAME_TIMEOUT):
            if self.frame_cdp is None:
                self.frame_cdp = await page.context.new_cdp_session(page)
            captured = await self.frame_cdp.send("Page.captureScreenshot", {
                "format": "jpeg", "quality": _FRAME_JPEG_QUALITY, "optimizeForSpeed": True,
            })
        return b64decode(captured["data"]), self._is_login_page(urlsplit(self.active_page().url))

    async def input(self, payload: dict[str, Any]) -> dict[str, str]:
        """将人工指令转成固定的鼠标、键盘或纯文字输入。"""
        page = self.active_page()
        kind = payload.get("kind")
        if kind == "click":
            x, y = payload.get("x"), payload.get("y")
            if (
                not isinstance(x, (int, float))
                or not isinstance(y, (int, float))
                or isinstance(x, bool)
                or isinstance(y, bool)
                or not (0 <= x <= 1 and 0 <= y <= 1)
            ):
                raise RunnerError("invalid_input", "点击位置必须为 0 到 1 的归一化坐标", 422)
            width, height = _VIEWPORT["width"], _VIEWPORT["height"]
            await page.mouse.click(min(math.floor(x * width), width - 1), min(math.floor(y * height), height - 1))
        elif kind == "key":
            key = payload.get("key")
            if not isinstance(key, str) or key not in _SAFE_KEYS:
                raise RunnerError("invalid_input", "此按键不在接管范围内", 422)
            await page.keyboard.press(key)
        elif kind == "text":
            text = payload.get("text")
            if not isinstance(text, str) or not text or len(text) > _MAX_INPUT_CHARS:
                raise RunnerError("invalid_input", "输入文字长度无效", 422)
            await page.keyboard.insert_text(text)
        else:
            raise RunnerError("invalid_input", "接管操作类型无效", 422)
        return await self.details()

    async def _read_page(self, columns: list[str] | None) -> dict[str, Any]:
        """以固定脚本验证登录标记并按需提取可见列。"""
        if self.main_document_status == 401:
            raise RunnerError("login_required", "请先登录站点再继续", 409)
        if self.main_document_status == 403:
            raise RunnerError("permission_denied", "当前站点账号没有权限读取此页面", 403)
        if self.main_document_status == 502:
            raise RunnerError("page_connection_failed", "云浏览器无法连接目标网站", 502)
        if self.main_document_status == 504:
            raise RunnerError("page_load_timeout", "目标页面加载超时", 504)
        if self.main_document_status is not None and self.main_document_status >= 400:
            raise RunnerError("target_unavailable", "目标页面暂时无法加载", 409)
        result = cast(
            dict[str, Any],
            await self.active_page().evaluate(
                _READ_PAGE,
                {
                    "columns": columns,
                    "accountSelector": self.settings.account_selector,
                    "rowLimit": _MAX_ROWS,
                    "cellLimit": _MAX_CELL_CHARS,
                    "textLimit": _MAX_TOTAL_CHARS,
                },
            ),
        )
        self.active_page()
        error = result.get("error")
        if error == "login_required":
            raise RunnerError(error, "请先登录试点站点并打开指定页面", 409)
        if error == "unreadable_table":
            raise RunnerError(error, "页面未找到包含指定列的唯一可读表格", 422)
        if error == "read_limit":
            raise RunnerError(error, "指定列的数据超出一次读取的行数或文字限制", 422)
        return result

    async def _prepare_target(self, *, exact: bool = False) -> None:
        """Sequence 登录后会进入聊天页，读取前让同一个标签页回到任务目标。"""
        page = self.active_page()
        current = urlsplit(page.url)
        target = urlsplit(self.target_url)
        if self._is_login_page(current):
            raise RunnerError("login_required", "请先登录试点站点", 409)
        current_location = _overview_location(current) if exact else (current.path, current.query, current.fragment)
        target_location = _overview_location(target) if exact else (target.path, target.query, target.fragment)
        if current_location != target_location:
            await self._navigate(page, self.target_url)
        current = urlsplit(self.active_page().url)
        current_path = current.path.rstrip("/")
        if self._is_login_page(current):
            raise RunnerError("login_required", "请先登录试点站点", 409)
        if exact:
            if _overview_location(current) != target_location:
                raise RunnerError("target_unavailable", _TARGET_UNAVAILABLE, 409)
        elif current_path != target.path.rstrip("/"):
            raise RunnerError("target_unavailable", "试点页面未加载任务的初始地址", 409)

    def _is_login_page(self, current: SplitResult) -> bool:
        """识别站点的普通登录页以及单页应用的登录路由。"""
        login = urlsplit(self.settings.login_page)
        if current.path.rstrip("/") != login.path.rstrip("/"):
            return False
        if login.fragment:
            return current.fragment.split("?", 1)[0].rstrip("/") == login.fragment.rstrip("/")
        return True

    async def _wait_for_visible(self, selector: str) -> None:
        """为页面异步认证或排程刷新保留短暂等待窗口。"""
        try:
            await self.active_page().locator(selector).first.wait_for(state="visible", timeout=_PAGE_READY_TIMEOUT_MS)
        except Error:
            self.active_page()

    async def read(self, requested: object) -> dict[str, Any]:
        """读取请求声明的列并保留列顺序，列名必须精确匹配页面。"""
        if (
            not isinstance(requested, list)
            or not 1 <= len(requested) <= _MAX_COLUMNS
            or any(not isinstance(item, str) or not item.strip() or len(item) > _MAX_COLUMN_CHARS for item in requested)
            or len(set(requested)) != len(requested)
        ):
            raise RunnerError("invalid_columns", "请指定 1 到 20 个有效且不重复的列名", 422)
        await self._prepare_target()
        await self._wait_for_visible("[data-sequence-read-table]:visible, table:visible")
        result = await self._read_page(requested)
        return {**(await self.details()), **result}

    async def ready(self, *, initial: bool = True) -> dict[str, bool]:
        """在原标签页验证登录与目标页面，探测时不提取业务数据。"""
        page = self.active_page()
        current = urlsplit(page.url)
        if self._is_login_page(current):
            raise RunnerError("login_required", "请先登录站点再继续", 409)
        if page.url != self.target_url:
            allowed_landing = self.settings.login_success_path and current.path == self.settings.login_success_path
            if not allowed_landing and not self.login_response_ok:
                # 第三方认证可能有中转页，先验证登录信号再导航，避免抢走用户正在操作的页面。
                await self._read_page(None)
        if initial:
            await self._prepare_target(exact=True)
        await self._read_page(None)
        self.login_response_ok = False
        return {"ready": True}

    async def _page_step(self, step: dict[str, Any]) -> dict[str, Any]:
        """以同一个导航目标执行固定的只读观察或筛选动作。"""
        page = self.active_page()
        expected_url = page.url
        if not self.settings.browser_use_enabled:
            source = _PAGE_STEP_PATH.read_text(encoding="utf-8").replace("export function", "function", 1)
            return cast(dict[str, Any], await page.evaluate(f"args => ({source})(...args)", [expected_url, step]))
        if self.browser_use_environment is None:
            if self.profile is None:
                raise RunnerError("browser_use_unavailable", "浏览器接管环境尚未就绪", 502)
            try:
                port, endpoint = (Path(self.profile.name) / "DevToolsActivePort").read_text().splitlines()
                if not (port.isascii() and port.isdecimal() and 0 < int(port) < 65536
                        and re.fullmatch(r"/devtools/browser/[a-f0-9-]+", endpoint)):
                    raise ValueError("unexpected local DevTools listener")
                browser = import_module("browser_use").Browser(
                    cdp_url=f"ws://127.0.0.1:{port}{endpoint}", keep_alive=True,
                    allowed_domains=[self.settings.origin.url],
                )
                self.browser_use = browser
                self.attaching_browser_use = True
                self.browser_use_environment = await browser.start()
            except (OSError, ValueError, RuntimeError, ImportError) as exc:
                raise RunnerError("browser_use_unavailable", "云端浏览器接管暂不可用", 502) from exc
            finally:
                self.attaching_browser_use = False
                for opened in page.context.pages:
                    if opened is not page:
                        await self._close_popup(opened)

        cdp = await page.context.new_cdp_session(page)
        try:
            target = (await cdp.send("Target.getTargetInfo"))["targetInfo"]["targetId"]
        finally:
            await cdp.detach()
        process = await asyncio.create_subprocess_exec(
            sys.executable, str(_BROWSER_USE_WORKER),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            env={
                **{key: value for key, value in os.environ.items() if key in {
                    "PATH", "PYTHONPATH", "SYSTEMROOT", "TEMP", "TMP", "HOME", "USERPROFILE",
                }},
                **(self.browser_use_environment or {}),
            },
        )
        try:
            stdout, _ = await process.communicate(
                json.dumps({"target_id": target, "url": expected_url, "step": step}).encode("utf-8"),
            )
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
        try:
            result = json.loads(stdout) if process.returncode == 0 else None
        except ValueError:
            result = None
        if not isinstance(result, dict):
            raise RunnerError("browser_use_unavailable", "云端浏览器未返回有效的标签页结果", 502)
        return result

    async def workflow(self, requested: dict[str, Any]) -> dict[str, Any]:
        """验证当前账号并对同一个任务标签页执行一次观察或查询步骤。"""
        if requested.get("initial") is True:
            await self._prepare_target(exact=True)
        await self._read_page(None)
        action = requested.get("action")
        issue = None
        if action is not None:
            if (not isinstance(action, dict) or set(action) - {"kind", "label", "value"}
                    or action.get("kind") not in ("click", "filter")
                    or not isinstance(action.get("label"), str) or not 1 <= len(action["label"]) <= 100
                    or (action["kind"] == "filter"
                        and (not isinstance(action.get("value"), str) or len(action["value"]) > 100))):
                raise RunnerError("invalid_workflow_action", "需要有效的只读页面操作", 422)
            step_id = requested.get("step_id")
            if not isinstance(step_id, str) or len(step_id) != 36:
                raise RunnerError("missing_step_id", "需要有效的网页操作编号", 422)
            if step_id not in self.workflow_receipts:
                # 操作提交后若失去回执，续跑只观察新页面，避免把同一次翻页执行两次。
                self.workflow_receipts[step_id] = "submitted"
                applied = await self._page_step({"action": action})
                self.workflow_receipts[step_id] = "applied" if applied.get("applied") is True else "control_changed"
            receipt = self.workflow_receipts[step_id]
            if receipt != "applied":
                issue = "control_changed" if receipt == "control_changed" else "action_unconfirmed"
            await self.active_page().wait_for_load_state("domcontentloaded")
            await self._read_page(None)
        table_focus = requested.get("table_focus")
        if not isinstance(table_focus, list):
            table_focus = []
        state = await self._page_step({
            "tableFocus": [word for word in table_focus[:6] if isinstance(word, str) and 0 < len(word) <= 80],
        })
        page = self.active_page()
        if "error" in state:
            raise RunnerError("target_unavailable", "页面正在切换，请重新读取", 409)
        return {**(await self.details()), "document_url": page.url, **state, "step_issue": issue}

    async def overview(self) -> PageOverview:
        """仅从已登录的原任务页面提取有界的可见文字和表头。"""
        await self._prepare_target(exact=True)
        page = self.active_page()
        expected_url = page.url
        await self._wait_for_visible(self.settings.account_selector)
        result = cast(
            dict[str, Any],
            await page.evaluate(
                _READ_OVERVIEW,
                {
                    "expectedUrl": expected_url,
                    "limits": _OVERVIEW_LIMITS,
                    "accountSelector": self.settings.account_selector,
                },
            ),
        )
        self.active_page()
        error = result.get("error")
        if error in _OVERVIEW_ERRORS:
            detail, status = _OVERVIEW_ERRORS[error]
            raise RunnerError(error, detail, status)
        overview = cast(PageOverview, result["overview"])
        if (await self._read_page(None))["account"] != result["account"]:
            detail, status = _OVERVIEW_ERRORS["login_required"]
            raise RunnerError("login_required", detail, status)
        if overview["url"] != expected_url or self.active_page().url != expected_url:
            raise RunnerError("target_unavailable", _TARGET_UNAVAILABLE, 409)
        return overview

    async def _inspect_field(self, label: str) -> ControlMetadata | None:
        """用 Playwright 的原生 label 和可访问名称匹配现有控件。"""
        page = self.active_page()
        named = page.get_by_label(label, exact=True)
        for role in _PREVIEW_ROLES:
            named = named.or_(page.get_by_role(role, name=label, exact=True))
        candidates = named.and_(page.locator(_PREVIEW_CONTROLS))
        try:
            await candidates.filter(visible=True).first.wait_for(state="visible", timeout=_PAGE_READY_TIMEOUT_MS)
        except Error:
            self.active_page()
        return cast(
            ControlMetadata | None,
            await candidates.evaluate_all(
                _INSPECT_FIELD,
                {
                    "controlsSelector": _PREVIEW_CONTROLS,
                    "optionLimit": _MAX_PREVIEW_OPTIONS,
                    "valueLimit": _MAX_PREVIEW_VALUE_CHARS * 2,
                },
            ),
        )

    async def preview(self, requested: object) -> dict[str, str | list[PreviewField]]:
        """核验登录页面上的全部预览字段，浏览器只读取控件元数据。"""
        fields = _preview_fields(requested)
        await self._prepare_target()
        page_url = self.active_page().url
        current = urlsplit(page_url)
        target = urlsplit(self.target_url)
        if (current.query, current.fragment) != (target.query, target.fragment):
            raise RunnerError("target_unavailable", "试点页面未停留在任务初始地址", 409)
        await self._wait_for_visible(self.settings.account_selector)
        account = (await self._read_page(None))["account"]
        used_controls: set[int] = set()
        for requested_field in fields:
            control = await self._inspect_field(requested_field["label"])
            if (
                control is None
                or control["index"] in used_controls
                or not _value_matches_control(requested_field["value"], control)
            ):
                raise RunnerError("unreadable_form", "页面未找到唯一可编辑字段，或字段值与控件不匹配", 422)
            used_controls.add(control["index"])
        if (await self._read_page(None))["account"] != account:
            raise RunnerError("login_required", "请先登录试点站点并打开指定页面", 409)
        details = await self.details()
        if self.active_page().url != page_url:
            raise RunnerError("target_unavailable", "试点页面未停留在任务初始地址", 409)
        return {**details, "account": account, "fields": fields}

    async def state(self) -> dict[str, Any]:
        """仅在确认登录的页面导出该站点登录状态。"""
        await self._prepare_target()
        await self._wait_for_visible(self.settings.account_selector)
        await self._read_page(None)
        page = self.active_page()
        slot = await page.evaluate("(key) => sessionStorage.getItem(key)", _SLOT_KEY)
        state = cast(dict[str, Any], await page.context.storage_state())
        state["session_storage"] = {_SLOT_KEY: slot}
        filtered, session_storage = _state_for_origin(state, self.settings.origin)
        await self._read_page(None)
        return {"storage_state": {**(filtered or {}), "session_storage": session_storage}}

    async def close(self) -> None:
        """正常回收会话进程，并限制等待时间。"""
        self.closed = True
        if self.frame_cdp is not None:
            with suppress(Error, TimeoutError):
                await asyncio.wait_for(self.frame_cdp.detach(), _FRAME_TIMEOUT)
            self.frame_cdp = None
        if self.browser_use is not None:
            with suppress(Exception):
                await asyncio.wait_for(self.browser_use.stop(), _CLOSE_TIMEOUT)
        if self.persistent_context is not None:
            with suppress(Error, TimeoutError):
                await asyncio.wait_for(self.persistent_context.close(), _CLOSE_TIMEOUT)
        if self.profile is not None:
            with suppress(OSError):
                self.profile.cleanup()
        if self.browser is not None:
            try:
                await asyncio.wait_for(self.browser.close(), _CLOSE_TIMEOUT)
            except (Error, TimeoutError):
                pass


class Sessions:
    """管理进程内会话配额、串行调用和空闲回收。"""

    def __init__(self, settings: Settings, chromium: BrowserType, proxy_url: str) -> None:
        """初始化单工作进程的会话索引。"""
        self.settings = settings
        self.chromium = chromium
        self.proxy_url = proxy_url
        self._sessions: dict[UUID, Session] = {}

    async def create(self, identifier: UUID, url: str, state: object) -> dict[str, str]:
        """启动指定 ID 的新会话，预留配额以避免并发超量。"""
        if identifier in self._sessions:
            raise RunnerError("duplicate_session", "浏览器会话已存在", 409)
        if len(self._sessions) >= self.settings.max_sessions:
            raise RunnerError("session_limit", "当前云浏览器会话已满", 429)
        if not self.settings.origin.allows(url):
            raise RunnerError("origin_blocked", "起始地址超出配置的试点站点", 422)
        session = Session(self.settings)
        self._sessions[identifier] = session
        started = False
        try:
            async with session.lock:
                async with asyncio.timeout(_START_TIMEOUT):
                    result = await session.start(self.chromium, self.proxy_url, url, state)
                    started = True
                    return result
        except (PlaywrightTimeoutError, TimeoutError):
            raise RunnerError("browser_start_timeout", "启动云浏览器或加载首个页面超时", 504) from None
        except Error:
            if session.blocked_navigation:
                raise RunnerError("origin_blocked", "起始页跳转到了试点站点之外", 422) from None
            raise RunnerError("browser_start_failed", "浏览器或试点页面暂时无法打开", 502) from None
        finally:
            session.last_used = time.monotonic()
            if not started:
                await self.close(identifier)

    async def use(self, identifier: UUID, operation: Callable[[Session], Awaitable[T]]) -> T:
        """串行执行同会话的访问，超时返回可预期的固定错误。"""
        session = self._sessions.get(identifier)
        if session is None:
            raise RunnerError("session_gone", "浏览器会话已结束", 404)
        try:
            await asyncio.wait_for(session.lock.acquire(), timeout=_LOCK_TIMEOUT)
        except TimeoutError:
            raise RunnerError("session_busy", "浏览器正在处理上一项操作", 409) from None
        try:
            session.active_page()
            async with asyncio.timeout(_ACTION_TIMEOUT):
                return await operation(session)
        except (PlaywrightTimeoutError, TimeoutError):
            session.active_page()
            raise RunnerError("page_load_timeout", "目标页面加载或浏览器操作超时", 504) from None
        except Error:
            session.active_page()
            raise RunnerError("browser_action_failed", "当前页面暂时无法完成该操作", 409) from None
        finally:
            session.last_used = time.monotonic()
            session.lock.release()

    async def close(self, identifier: UUID, *, idle_before: float | None = None) -> None:
        """回收指定会话，重复关闭可以安全重试。"""
        session = self._sessions.get(identifier)
        if session is None:
            return
        async with session.lock:
            if self._sessions.get(identifier) is session and (idle_before is None or session.last_used <= idle_before):
                await session.close()
                self._sessions.pop(identifier, None)

    async def close_all(self) -> None:
        """在服务退出前回收全部进程。"""
        await asyncio.gather(*(self.close(identifier) for identifier in tuple(self._sessions)))

    async def expire_idle(self) -> None:
        """周期性关闭不在处理操作的空闲会话。"""
        interval = min(self.settings.idle_seconds / 2, 5.0)
        while True:
            await asyncio.sleep(interval)
            idle_before = time.monotonic() - self.settings.idle_seconds
            expired = [
                identifier
                for identifier, session in self._sessions.items()
                if not session.lock.locked() and session.last_used <= idle_before
            ]
            await asyncio.gather(*(self.close(identifier, idle_before=idle_before) for identifier in expired))
