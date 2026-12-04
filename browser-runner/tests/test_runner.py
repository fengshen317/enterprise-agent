"""通过实际 Chromium 验证接管、只读和恢复流程。"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from starlette.testclient import TestClient

from egress import Origin, OriginProxy
from server import create_app
from sessions import Settings

_TOKEN = "browser-runner-fixture-token"
_SLOT = "42" * 16
_HEADERS = {"Authorization": f"Bearer {_TOKEN}"}
_DEFAULT_LOGIN_PATH = "/api/auth/login"
_HASHED_LOGIN_PAGE = "/login-entry#/login"
_HASHED_LOGIN_PATH = "/jswf/login"
_LOGIN_PAGE = """
<!doctype html><html lang="zh"><meta charset="utf-8"><title>排程试点</title>
<style>
  #username, #password { position:absolute; left:50px; width:240px; height:28px; }
  #username { top:45px; }
  #password { top:90px; }
</style>
<form id="login"><input id="username"><input type="password" id="password"><button>登录</button></form>
<main id="schedule"></main>
<script>
  const slot = sessionStorage.getItem("ea-session-slot") ?? "SLOT_VALUE";
  sessionStorage.setItem("ea-session-slot", slot);
  const headers = { "X-Session-Slot": slot };
  const login = document.getElementById("login");
  const schedule = document.getElementById("schedule");
  const render = async () => {
    const response = await fetch("/api/auth/me", { headers });
    if (!response.ok) return;
    const authenticated = await response.json();
    login.hidden = true;
    if (location.pathname === "/login") {
      history.replaceState(null, "", "/chat");
      return;
    }
    schedule.dataset.sequenceAccount = authenticated.user.username;
    schedule.innerHTML = '<div data-sequence-read-table="名称,状态,备注">'
      + '<div data-sequence-read-row><b data-sequence-read-column="名称">晨会整理</b>'
      + '<span data-sequence-read-column="状态">已暂停</span>'
      + '<span data-sequence-read-column="备注">不应返回</span></div>'
      + '<div data-sequence-read-row><b data-sequence-read-column="名称">资料检查</b>'
      + '<span data-sequence-read-column="状态">已暂停</span>'
      + '<span data-sequence-read-column="备注">不应返回</span></div>'
      + '</div>';
  };
  login.onsubmit = async event => {
    event.preventDefault();
    await fetch("/api/auth/login", {
      method: "POST",
      headers: { ...headers, "Content-Type": "application/json" },
      body: JSON.stringify({
        username: document.getElementById("username").value,
        password: document.getElementById("password").value,
      }),
    });
    await render();
  };
  void render();
</script>
""".replace("SLOT_VALUE", _SLOT)
_NATIVE_PAGE = """
<!doctype html><meta charset="utf-8"><title>表格</title>
<main data-sequence-account="tester">
<table><thead><tr><th>序号</th><th>名称</th><th>状态</th></tr></thead><tbody>
<tr><td>1</td><td>验证归档</td><td>待办</td></tr>
<tr hidden><td>2</td><td>隐藏记录</td><td>略</td></tr>
</tbody></table></main>
"""
_WORKFLOW_PAGE = """
<!doctype html><meta charset="utf-8"><title>早会日报</title>
<main data-sequence-account="tester">
  <div class="el-radio-group">
    <label role="radio" onclick="document.querySelector('section').hidden = false">设备运转率 &#xE087;</label>
  </div>
  <section hidden>
    <label for="date">日期</label><input id="date" type="date">
    <div class="el-table">
      <table><thead><tr><th>设备</th><th>运转率</th><th>操作</th></tr></thead></table>
      <table><tbody><tr><td id="device">压机 1</td><td>72%</td><td><button>创建任务</button></td></tr></tbody></table>
    </div>
    <button type="button" onclick="window.row = (window.row ?? 1) + 1;
      document.querySelector('#device').textContent = '压机 ' + window.row">下一页</button>
  </section>
</main>
"""
_WORKFLOW_CHART = """
<!doctype html><meta charset="utf-8"><title>图表日报</title>
<main data-sequence-account="tester">
  <table><thead><tr><th>告警状态</th></tr></thead><tbody><tr><td>已确认</td></tr></tbody></table>
  <div _echarts_instance_="test" style="width:400px;height:240px"><canvas></canvas></div>
  <div hidden _echarts_instance_="hidden"></div>
</main>
<script>
window.echarts = { getInstanceByDom: () => ({ getOption: () => ({
  xAxis: [{type: 'category', name: '设备', data: ['历史设备', '压机 1', '压机 2']}],
  yAxis: [{axisLabel: {formatter: '{value}%'}}],
  legend: [{selected: {隐藏运转率: false}}],
  dataZoom: [{xAxisIndex: [0], startValue: 1, endValue: 2}],
  series: [
    {type: 'line', name: '设备运转率', data: [99, 91.9, 72]},
    {type: 'line', name: '目标运转率', data: [100, 93, 85]},
    {type: 'line', name: '隐藏运转率', data: [1, 2, 3]},
    {type: 'bar', name: '白班', data: [15, 16, 17]},
  ],
}) }) };
</script>
"""
_OVERVIEW_PAGE = f"""
<!doctype html><meta charset="utf-8"><title>{"题" * 241}</title>
<nav>页外导航</nav>
<main data-sequence-account="tester">
<h1>概览正文</h1><p hidden>隐藏秘密</p>
<input value="表单输入值">
<textarea>默认编辑文字</textarea><div contenteditable>编辑区草稿</div>
<table><thead><tr><th>{"表" * 81}</th><th>{"列" * 80}</th></tr></thead></table>
<table><thead><tr><th>长度</th></tr></thead><tbody><tr><td>原始行值</td></tr></tbody></table>
<p>{"字" * 8_001}</p>
</main>
<script>
const report = () => fetch("/form-event");
new MutationObserver(report).observe(document.querySelector("main"), {{
  subtree: true, attributes: true, childList: true, characterData: true
}});
for (const kind of ["input", "click", "focusin", "submit"]) document.addEventListener(kind, report);
</script>
"""
_WRITE_PAGE = """
<!doctype html><title>边界</title>
<button autofocus onclick="fetch('/api/schedules', { method: 'POST' }).catch(() => {})">尝试写入</button>
<img src="PROBE_URL/not-allowed">
"""
_FORM_PAGE = """
<!doctype html><meta charset="utf-8"><title>申请登记</title>
<main data-sequence-account="tester">
<form>
  <div hidden><input aria-label="申请名称"></div>
  <label for="title">申请名称</label><input id="title" value="原名称" maxlength="12">
  <span id="notes-label">申请备注</span><textarea aria-labelledby="notes-label">原备注</textarea>
  <select aria-label="进度">
    <option value="draft" selected>草稿</option>
    <option value="pending">待审核</option>
    <option value="reviewed" disabled>已审核</option>
    <option value="hidden" hidden>隐藏</option>
    <optgroup label="停用" disabled><option value="archived">已归档</option></optgroup>
    <option value="same">相同</option><option value="other">same</option>
  </select>
  <label>备份密码<input type="password"></label>
  <input autocomplete="one-time-code" aria-label="验证码">
  <input aria-label="只读" readonly>
  <div style="opacity: 0"><input aria-label="不可见"></div>
  <div inert><input aria-label="未激活"></div>
  <fieldset disabled><input aria-label="不可用"></fieldset>
  <input aria-label="重名"><textarea aria-label="重名"></textarea>
  <input type="file" aria-label="附件">
  <button>保存</button>
</form></main>
<script>
  const report = () => fetch("/form-event");
  const form = document.querySelector("form");
  for (const kind of ["beforeinput", "input", "change", "click", "focusin", "submit"]) {
    form.addEventListener(kind, report);
  }
  for (const control of form.querySelectorAll("input, textarea, select")) {
    for (const key of ["value", "selectedIndex"]) {
      const native = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(control), key);
      if (native?.set) {
        Object.defineProperty(control, key, {
          get: () => native.get.call(control),
          set: value => { report(); native.set.call(control, value); },
        });
      }
    }
  }
  new MutationObserver(report).observe(form, { attributes: true, subtree: true, childList: true, characterData: true });
</script>
"""


@dataclass
class Site:
    """测试站点记录请求方法和路径，避免收集输入内容。"""

    url: str = ""
    probe_url: str = ""
    redirect_login: bool = False
    requests: list[tuple[str, str]] = field(default_factory=list)
    qr_tokens: dict[str, bool] = field(default_factory=dict)


@contextmanager
def _site(*, hash_login: bool = False, workflow_page: str = _WORKFLOW_PAGE) -> Iterator[Site]:
    """启动一个隔离的回环测试站点。"""
    site = Site()
    login_path = _HASHED_LOGIN_PATH if hash_login else _DEFAULT_LOGIN_PATH
    login_page = _LOGIN_PAGE
    if hash_login:
        login_page = login_page.replace(_DEFAULT_LOGIN_PATH, login_path).replace(
            'location.pathname === "/login"', 'location.hash === "#/login"',
        )

    class Handler(BaseHTTPRequestHandler):
        """提供最小的站点登录和排程页面。"""

        def log_message(self, *_: object) -> None:
            """关闭访问日志，使测试覆盖真实的静默调用方式。"""

        def _send(
            self,
            status: int,
            content: str = "",
            *,
            kind: str = "text/html",
            **headers: str,
        ) -> None:
            """发送带明确长度的测试响应。"""
            body = content.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_GET(self) -> None:
            """返回页面、登录标记或重定向目标。"""
            path = self.path.partition("?")[0]
            site.requests.append(("GET", path))
            if path in {"/schedules", "/application", "/workflow-report"}:
                if f"sequence_session_{_SLOT}=test-session" in self.headers.get("Cookie", ""):
                    page = {"/schedules": _LOGIN_PAGE, "/application": _FORM_PAGE, "/workflow-report": workflow_page}
                    self._send(200, page[path])
                else:
                    redirect = _HASHED_LOGIN_PAGE if hash_login else "/login?return_token=test"
                    self._send(302, Location=redirect)
            elif path == "/qr-report":
                if "sequence_qr=verified" in self.headers.get("Cookie", ""):
                    self._send(200, _WORKFLOW_PAGE)
                else:
                    code = uuid4().hex
                    site.qr_tokens[code] = False
                    self._send(302, Location=f"/qr-entry?code={code}#/login")
            elif path == "/qr-entry":
                self._send(200, """<!doctype html><meta charset="utf-8"><title>扫码登录</title>
<h1>扫码登录</h1>
<script>
const code = new URLSearchParams(location.search).get("code");
const watch = setInterval(async () => {
  const reply = await fetch("/qr-status/" + code);
  if (reply.ok) {
    clearInterval(watch);
    location.replace("/qr-report");
  }
}, 100);
</script>""")
            elif path.startswith("/qr-status/"):
                if site.qr_tokens.get(path.rsplit("/", 1)[1]):
                    self._send(200, Set_Cookie="sequence_qr=verified; Path=/; HttpOnly")
                else:
                    self._send(404)
            elif path.startswith("/qr-test-approve/") and path.rsplit("/", 1)[1] in site.qr_tokens:
                # 另一个 HTTP 客户端模拟手机确认，仅限该次随机挑战。
                site.qr_tokens[path.rsplit("/", 1)[1]] = True
                self._send(200)
            elif path in {"/login", "/login-entry"}:
                self._send(200, login_page)
            elif path == "/workflow-chart":
                self._send(200, _WORKFLOW_CHART)
            elif path == "/native":
                self._send(200, _NATIVE_PAGE)
            elif path == "/overview":
                self._send(200, _OVERVIEW_PAGE)
            elif path == "/overview-private":
                self._send(200, _NATIVE_PAGE.replace('data-sequence-account="tester"', ""))
            elif path == "/forbidden":
                self._send(403, "<h1>权限不足</h1>")
            elif path == "/connection-failed":
                self._send(502, "<h1>连接失败</h1>")
            elif path == "/load-timeout":
                self._send(504, "<h1>页面超时</h1>")
            elif path == "/overview-password":
                self._send(200, _NATIVE_PAGE.replace("</main>", '<input type="password"></main>'))
            elif path == "/overview-anchor":
                self._send(200, _NATIVE_PAGE + """
<script>
const redirect = () => history.replaceState(null, "", "#destination");
window.addEventListener("hashchange", redirect);
redirect();
</script>
""")
            elif path in {"/overview-moved", "/overview-moved/"}:
                if path.endswith("/") or self.path.endswith("?different=0"):
                    self._send(302, Location="/overview-moved?different=1#destination")
                else:
                    self._send(200, _NATIVE_PAGE)
            elif path == "/boundary":
                self._send(200, _WRITE_PAGE.replace("PROBE_URL", site.probe_url))
            elif path == "/redirect":
                self._send(302, Location=f"{site.probe_url}/not-allowed")
            elif path == "/api/auth/me":
                cookie = self.headers.get("Cookie", "")
                if self.headers.get("X-Session-Slot") == _SLOT and f"sequence_session_{_SLOT}=test-session" in cookie:
                    self._send(200, '{"user":{"username":"tester"}}', kind="application/json")
                else:
                    self._send(401)
            else:
                self._send(404)

        def do_POST(self) -> None:
            """仅正确的测试登录输入才获取 HttpOnly 会话 Cookie。"""
            site.requests.append(("POST", self.path))
            if self.path == login_path:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                if site.redirect_login:
                    self._send(307, Location="/api/schedules")
                elif self.headers.get("X-Session-Slot") == _SLOT and body == {
                    "username": "tester",
                    "password": "test-only-password",
                }:
                    self._send(
                        200,
                        "{}",
                        kind="application/json",
                        Set_Cookie=f"sequence_session_{_SLOT}=test-session; HttpOnly; Path=/",
                    )
                else:
                    self._send(401)
            else:
                self._send(204)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    site.url = f"http://127.0.0.1:{server.server_port}"
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield site
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


@pytest.fixture
def chromium_path() -> str | None:
    """选用环境配置、Windows 上的 Chrome 或 Playwright 自带浏览器。"""
    executable = os.environ.get("BROWSER_CHROMIUM_EXECUTABLE")
    if executable:
        return executable
    windows_chrome = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    if windows_chrome.is_file():
        return str(windows_chrome)
    return None


@contextmanager
def _runner(
    site: Site, browser: str | None, *, idle: float = 60, capacity: int = 4, browser_use: bool = False,
    login_page: str = "/login", login_path: str = _DEFAULT_LOGIN_PATH,
) -> Iterator[TestClient]:
    """启动与生产使用相同 ASGI 接口的浏览器运行器。"""
    config = Settings(
        origin=Origin.from_setting(site.url),
        token=_TOKEN,
        max_sessions=capacity,
        idle_seconds=idle,
        executable_path=browser,
        chromium_sandbox=os.environ.get("BROWSER_CHROMIUM_SANDBOX", "1") == "1",
        browser_use_enabled=browser_use,
        login_page=login_page,
        login_path=login_path,
    )
    with TestClient(create_app(config), headers=_HEADERS) as client:
        yield client


def _open(
    client: TestClient,
    url: str,
    *,
    state: object = None,
) -> tuple[str, httpx.Response]:
    """提交带随机 UUID 的会话创建命令。"""
    identifier = str(uuid4())
    reply = client.post("/sessions", json={"id": identifier, "url": url, "storage_state": state})
    return f"/sessions/{identifier}", reply


def _manual_login(client: TestClient, session: str) -> None:
    """通过画面坐标、全选替换和 Enter 提交测试页面登录表单。"""
    for payload in (
        {"kind": "click", "x": 0.08, "y": 0.07},
        {"kind": "text", "text": "temporary-test-value"},
        {"kind": "key", "key": "ControlOrMeta+A"},
        {"kind": "text", "text": "tester"},
        {"kind": "click", "x": 0.08, "y": 0.13},
        {"kind": "text", "text": "test-only-password"},
        {"kind": "key", "key": "Enter"},
    ):
        assert client.post(session + "/input", json=payload).status_code == 200


def _post_when_ready(client: TestClient, endpoint: str, payload: dict[str, object]) -> httpx.Response:
    """等待测试站点异步登录或加载目标页面。"""
    deadline = time.monotonic() + 3
    while True:
        reply = client.post(endpoint, json=payload)
        if reply.status_code != 409 or time.monotonic() > deadline:
            return reply
        time.sleep(0.05)


@pytest.mark.parametrize(
    "url",
    [
        "http://pilot.test/schedules",
        "https://pilot.test:444/schedules",
        "https://elsewhere.test/schedules",
        "https://pilot.test@another.test/schedules",
        "https://pilot.test\\@another.test/schedules",
        "https://%70ilot.test/schedules",
        "https://pilot.test:0/schedules",
        "ftp://pilot.test/schedules",
    ],
)
def test_origin_rejects_different_or_ambiguous_authorities(url: str) -> None:
    """只允许相同协议、主机名和有效端口。"""
    origin = Origin.from_setting("https://pilot.test")
    assert origin.allows("https://pilot.test:443/schedules")
    assert not origin.allows(url)


def test_tls_proxy_only_tunnels_its_known_destination() -> None:
    """代理的 CONNECT 不允许更换站点、端口或协议。"""
    proxy = OriginProxy(Origin.from_setting("https://pilot.test"))
    assert proxy._allowed_request(b"CONNECT pilot.test:443 HTTP/1.1\r\n\r\n") == b""
    assert proxy._allowed_request(b"CONNECT pilot.test:80 HTTP/1.1\r\n\r\n") is None
    assert proxy._allowed_request(b"CONNECT 127.0.0.1:443 HTTP/1.1\r\n\r\n") is None
    assert proxy._allowed_request(b"GET https://pilot.test HTTP/1.1\r\n\r\n") is None


def test_live_login_and_storage_restore(chromium_path: str | None) -> None:
    """验证私有画面、人工登录、列白名单和跨进程登录状态恢复。"""
    with _site() as site, _runner(site, chromium_path) as client:
        target = f"{site.url}/schedules"
        session, created = _open(client, f"{target}?return_token=test#fragment")
        assert created.status_code == 200, created.json()
        assert created.json() == {"url": f"{site.url}/login", "title": "排程试点"}
        assert client.get(session + "/frame", headers={"Authorization": ""}).status_code == 401
        frame = client.get(session + "/frame")
        assert frame.status_code == 200
        assert frame.headers["content-type"] == "image/jpeg"
        assert frame.headers["cache-control"] == "no-store"
        assert frame.headers["x-sequence-browser-login"] == "waiting"
        assert frame.content.startswith(b"\xff\xd8")
        assert client.get(session + "/state").json()["code"] == "login_required"
        assert client.post(session + "/read", json={"columns": ["名称"]}).json()["code"] == "login_required"
        assert client.post(session + "/overview", headers={"Authorization": ""}).status_code == 401
        assert client.post(session + "/overview").json()["code"] == "login_required"
        assert client.post(session + "/ready").json()["code"] == "login_required"

        _manual_login(client, session)
        assert _post_when_ready(client, session + "/ready", {}).json() == {"ready": True}
        overview = _post_when_ready(client, session + "/overview", {})
        assert overview.status_code == 200, overview.json()
        assert overview.json()["url"] == f"{target}?return_token=test#fragment"
        selected = _post_when_ready(client, session + "/read", {"columns": ["状态", "名称"]})
        assert selected.status_code == 200, selected.json()
        assert selected.json() == {
            "url": target,
            "title": "排程试点",
            "account": "tester",
            "columns": ["状态", "名称"],
            "rows": [["已暂停", "晨会整理"], ["已暂停", "资料检查"]],
        }
        assert client.post(session + "/read", json={"columns": ["名"]}).json()["code"] == "unreadable_table"
        assert client.post(session + "/read", json={"columns": ["名称", "名称"]}).json()["code"] == "invalid_columns"
        assert client.post(session + "/input", json={"kind": "key", "key": "Control+L"}).status_code == 422

        state = client.get(session + "/state").json()["storage_state"]
        assert state["session_storage"] == {"ea-session-slot": _SLOT}
        assert any(cookie["name"] == f"sequence_session_{_SLOT}" and cookie["httpOnly"] for cookie in state["cookies"])
        fresh, response = _open(client, target)
        assert response.status_code == 200, response.json()
        assert client.post(fresh + "/read", json={"columns": ["名称"]}).status_code == 409
        assert client.post(fresh + "/overview").json()["code"] == "login_required"
        restored, response = _open(client, target, state=state)
        assert response.status_code == 200, response.json()
        assert _post_when_ready(client, restored + "/read", {"columns": ["名称"]}).json()["rows"] == [
            ["晨会整理"], ["资料检查"]
        ]


@pytest.mark.parametrize("browser_use", [False, True])
def test_same_session_report_after_login(chromium_path: str | None, browser_use: bool) -> None:
    """同一份日报在两条驱动路径上可登录、选日期、切换栏目并翻页。"""
    if browser_use:
        pytest.importorskip("browser_use")
    with _site() as site, _runner(site, chromium_path, browser_use=browser_use) as client:
        session, created = _open(client, f"{site.url}/workflow-report")
        assert created.status_code == 200, created.json()
        assert client.post(session + "/workflow", json={"initial": True}).json()["code"] == "login_required"
        _manual_login(client, session)
        initial = _post_when_ready(client, session + "/workflow", {"initial": True})
        assert initial.status_code == 200, initial.json()
        assert [(control["kind"], control["label"]) for control in initial.json()["controls"]] == [
            ("click", "设备运转率"),
        ]
        opened = client.post(session + "/workflow", json={
            "step_id": str(uuid4()), "action": {"kind": "click", "label": "设备运转率"},
            "table_focus": ["运转率"],
        })
        assert opened.status_code == 200, opened.json()
        assert opened.json()["tables"][0]["rows"] == [["压机 1", "72%"]]
        assert opened.json()["available_headers"][0] == ["设备", "运转率"]
        filtered = client.post(session + "/workflow", json={
            "step_id": str(uuid4()), "action": {"kind": "filter", "label": "日期", "value": "2026-12-03"},
        })
        assert filtered.status_code == 200, filtered.json()
        assert any(
            (control["kind"], control["label"], control.get("value")) == ("filter", "日期", "2026-12-03")
            for control in filtered.json()["controls"]
        )
        action = {"step_id": str(uuid4()), "action": {"kind": "click", "label": "下一页"}}
        next_page = client.post(session + "/workflow", json=action)
        assert next_page.status_code == 200, next_page.json()
        assert next_page.json()["tables"][0]["rows"] == [["压机 2", "72%"]]
        assert client.post(session + "/workflow", json=action).json()["tables"][0]["rows"] == [["压机 2", "72%"]]
        second, created = _open(client, f"{site.url}/workflow-report")
        assert created.status_code == 200
        assert client.post(second + "/ready").json()["code"] == "login_required"


def test_hashed_qr_login_resumes_only_the_approved_browser(chromium_path: str | None) -> None:
    """模拟另一客户端确认扫码，原标签自动就绪且第二个会话仍等待。"""
    with _site() as site, _runner(site, chromium_path, login_page="/qr-entry#/login") as client:
        first, created = _open(client, site.url + "/qr-report")
        assert created.status_code == 200
        second, created = _open(client, site.url + "/qr-report")
        assert created.status_code == 200
        assert len(site.qr_tokens) == 2
        nonce = next(iter(site.qr_tokens))
        for session in (first, second):
            assert client.post(session + "/ready").json()["code"] == "login_required"
        assert httpx.get(site.url + f"/qr-test-approve/{nonce}", trust_env=False).status_code == 200
        assert _post_when_ready(client, first + "/ready", {}).json() == {"ready": True}
        result = client.post(first + "/workflow", json={"initial": True})
        assert result.status_code == 200
        assert result.json()["controls"][0]["label"] == "设备运转率"
        assert client.post(second + "/ready").json()["code"] == "login_required"
        assert client.delete(session).status_code == 204
        assert client.delete(session).status_code == 204
        assert client.get(session + "/frame").status_code == 404


def test_hashed_password_login_needs_its_exact_post_path(chromium_path: str | None) -> None:
    """哈希登录页和提交路径分别匹配，配置正确后在原会话读取日报。"""
    with _site(hash_login=True) as site:
        target = site.url + "/workflow-report"
        with _runner(site, chromium_path, login_page=_HASHED_LOGIN_PAGE) as client:
            session, created = _open(client, target)
            assert created.status_code == 200
            _manual_login(client, session)
            assert client.post(session + "/ready", json={"initial": True}).json()["code"] == "login_required"
            assert ("POST", _HASHED_LOGIN_PATH) not in site.requests

        with _runner(site, chromium_path, login_page=_HASHED_LOGIN_PAGE, login_path=_HASHED_LOGIN_PATH) as client:
            session, created = _open(client, target)
            assert created.status_code == 200
            assert client.post(session + "/ready", json={"initial": True}).json()["code"] == "login_required"
            _manual_login(client, session)
            assert _post_when_ready(client, session + "/ready", {"initial": True}).json() == {"ready": True}
            assert client.get(session + "/frame").headers["x-sequence-browser-login"] == "changed"
            assert ("POST", _HASHED_LOGIN_PATH) in site.requests
            report = client.post(session + "/workflow", json={"initial": True})
            assert report.status_code == 200, report.json()
            assert report.json()["url"] == target
            assert report.json()["controls"][0]["label"] == "设备运转率"


def test_workflow_ready_distinguishes_target_failures(chromium_path: str | None) -> None:
    """远端业务页面的权限拒绝、连接失败和超时返回各自的原因。"""
    with _site() as site, _runner(site, chromium_path) as client:
        for path, status, code in (
            ("/forbidden", 403, "permission_denied"),
            ("/connection-failed", 502, "page_connection_failed"),
            ("/load-timeout", 504, "page_load_timeout"),
        ):
            session, created = _open(client, site.url + path)
            assert created.status_code == 200
            probe = client.post(session + "/ready", json={"initial": True})
            assert probe.status_code == status
            assert probe.json()["code"] == code


@pytest.mark.parametrize("browser_use", [False, True])
def test_workflow_reads_focused_rendered_chart_only(chromium_path: str | None, browser_use: bool) -> None:
    """读出可见图表的运转率和目标，排除无关表格、隐藏图例及未显示的历史点。"""
    if browser_use:
        pytest.importorskip("browser_use")
    with _site() as site, _runner(site, chromium_path, browser_use=browser_use) as client:
        session, created = _open(client, site.url + "/workflow-chart")
        assert created.status_code == 200, created.json()
        report = client.post(session + "/workflow", json={"initial": True, "table_focus": ["运转率"]})
        assert report.status_code == 200, report.json()
        assert report.json()["tables"] == [{
            "columns": ["设备", "设备运转率", "目标运转率"], "truncated": False,
            "rows": [["压机 1", "91.9%", "93%"], ["压机 2", "72%", "85%"]],
        }]
        unrelated = client.post(session + "/workflow", json={"table_focus": ["不存在的列"]})
        assert unrelated.status_code == 200, unrelated.json()
        assert unrelated.json()["tables"] == []
        assert unrelated.json()["available_headers"] == [["告警状态"]]


def test_native_table_uses_only_visible_exact_columns(chromium_path: str | None) -> None:
    """读取普通表格时保留指定顺序并跳过隐藏记录。"""
    with _site() as site, _runner(site, chromium_path) as client:
        session, created = _open(client, f"{site.url}/native")
        assert created.status_code == 200, created.json()
        response = client.post(session + "/read", json={"columns": ["状态", "名称"]})
        assert response.status_code == 200, response.json()
        assert response.json()["rows"] == [["待办", "验证归档"]]


def test_overview_limits_content_without_interacting(chromium_path: str | None) -> None:
    """只返回现有可见文字和表头，并在超限时截断结果。"""
    with _site() as site, _runner(site, chromium_path) as client:
        target = f"{site.url}/overview?item=1#details"
        session, created = _open(client, target)
        assert created.status_code == 200, created.json()
        response = client.post(session + "/overview")
        assert response.status_code == 200, response.json()
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {
            "url": target,
            "title": "题" * 240,
            "text": "概览正文 " + "字" * 7_995,
            "table_headers": [["表" * 80, "列" * 80], ["长度"]],
            "truncated": True,
        }
        assert all(method == "GET" and path != "/form-event" for method, path in site.requests)


def test_overview_rejects_redirects_and_unverified_pages(chromium_path: str | None) -> None:
    """同站重定向必须保留目标地址，显示登录控件时继续人工登录。"""
    with _site() as site, _runner(site, chromium_path) as client:
        for path, code in (
            ("/overview-moved?different=0#destination", "target_unavailable"),
            ("/overview-moved/?different=1#destination", "target_unavailable"),
            ("/overview-anchor#start", "target_unavailable"),
            ("/overview-private", "login_required"),
            ("/overview-password", "login_required"),
        ):
            session, created = _open(client, site.url + path)
            assert created.status_code == 200, created.json()
            response = client.post(session + "/overview")
            assert response.status_code == 409, (path, response.json())
            assert response.json()["code"] == code
            assert set(response.json()) == {"code", "detail"}
            assert client.delete(session).status_code == 204

        session, created = _open(client, f"{site.url}/native?value=" + "A" * 2_048)
        assert created.status_code == 200, created.json()
        response = client.post(session + "/overview")
        assert response.status_code == 422, response.json()
        assert response.json()["code"] == "overview_url_limit"


def test_preview_matches_real_form_without_touching_the_page(chromium_path: str | None) -> None:
    """用真实 Chromium 验证预览需要登录，且不会操作控件或触发自动保存。"""
    with _site() as site, _runner(site, chromium_path) as client:
        target = f"{site.url}/application"
        session, created = _open(client, f"{target}?record=12#details")
        assert created.status_code == 200, created.json()
        fields = [
            {"label": "申请名称", "value": "新名称"},
            {"label": "申请备注", "value": "第一行\n第二行"},
            {"label": "进度", "value": "待审核"},
        ]
        assert client.post(session + "/preview", json={"fields": fields}).json()["code"] == "login_required"

        _manual_login(client, session)
        response = _post_when_ready(client, session + "/preview", {"fields": fields})
        assert response.status_code == 200, response.json()
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {"url": target, "title": "申请登记", "account": "tester", "fields": fields}
        assert client.post(
            session + "/preview", json={"fields": [{"label": "进度", "value": "pending"}]}
        ).status_code == 200

        for label, value in (
            ("申请名", "模糊匹配"),
            ("申请名称", "🚀" * 7),
            ("申请名称", "第一行\n第二行"),
            ("只读", "无效"),
            ("备份密码", "fixture"),
            ("验证码", "fixture"),
            ("不可见", "无效"),
            ("未激活", "无效"),
            ("不可用", "无效"),
            ("重名", "无效"),
            ("附件", "无效"),
            ("进度", "待"),
            ("进度", "reviewed"),
            ("进度", "hidden"),
            ("进度", "archived"),
            ("进度", "same"),
        ):
            invalid = [item for item in fields[:1] if item["label"] != label]
            invalid.append({"label": label, "value": value})
            response = client.post(session + "/preview", json={"fields": invalid})
            assert response.status_code == 422, (label, response.json())
            assert response.json()["code"] == "unreadable_form"
            assert "fields" not in response.json()

        assert not any(path == "/form-event" for _, path in site.requests)
        assert [path for method, path in site.requests if method == "POST"] == ["/api/auth/login"]


def test_preview_validates_entire_request_before_reading_page(chromium_path: str | None) -> None:
    """拒绝空字段、重复名称和超限请求，且错误响应不回显数据。"""
    with _site() as site, _runner(site, chromium_path) as client:
        session, created = _open(client, f"{site.url}/application")
        assert created.status_code == 200, created.json()
        field = {"label": "申请名称", "value": "测试内容"}
        for fields in (
            [],
            [{"label": "申请名称"}],
            [field, {"label": " 申请名称 ", "value": "应拒绝"}],
            [{"label": "申请备注", "value": "应拒绝" * 800}],
            [{"label": f"字段{index}", "value": "字" * 2_000} for index in range(10)],
        ):
            response = client.post(session + "/preview", json={"fields": fields})
            assert response.status_code == 422, response.json()
            assert response.json()["code"] == "invalid_fields"
            assert "fields" not in response.json()


def test_redirect_subresource_and_schedule_write_are_blocked(chromium_path: str | None) -> None:
    """真实浏览器不能通过其他回环端口加载内容，或向排程写接口发请求。"""
    with _site() as site, _site() as probe, _runner(site, chromium_path) as client:
        site.probe_url = probe.url
        assert _open(client, f"{probe.url}/not-allowed")[1].json()["code"] == "origin_blocked"
        assert _open(client, f"{site.url}/redirect")[1].json()["code"] == "origin_blocked"
        session, created = _open(client, f"{site.url}/boundary")
        assert created.status_code == 200, created.json()
        assert client.post(session + "/input", json={"kind": "key", "key": "Enter"}).status_code == 200
        site.redirect_login = True
        login, created = _open(client, f"{site.url}/schedules")
        assert created.status_code == 200, created.json()
        _manual_login(client, login)
        time.sleep(0.2)
        assert ("POST", "/api/auth/login") in site.requests
        assert ("POST", "/api/schedules") not in site.requests
        assert not probe.requests


def test_capacity_and_idle_expiry(chromium_path: str | None) -> None:
    """确认达到容量时拒绝新会话，已有会话空闲后释放容量。"""
    with _site() as site, _runner(site, chromium_path, idle=1, capacity=1) as client:
        target = f"{site.url}/native"
        session, created = _open(client, target)
        assert created.status_code == 200, created.json()
        assert _open(client, target)[1].status_code == 429
        time.sleep(2)
        assert client.get(session + "/frame").status_code == 404
        assert _open(client, target)[1].status_code == 200
