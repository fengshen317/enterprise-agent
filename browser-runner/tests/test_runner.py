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


@contextmanager
def _site() -> Iterator[Site]:
    """启动一个隔离的回环测试站点。"""
    site = Site()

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
            if path in {"/schedules", "/application"}:
                if f"sequence_session_{_SLOT}=test-session" in self.headers.get("Cookie", ""):
                    self._send(200, _LOGIN_PAGE if path == "/schedules" else _FORM_PAGE)
                else:
                    self._send(302, Location="/login?return_token=test")
            elif path == "/login":
                self._send(200, _LOGIN_PAGE)
            elif path == "/native":
                self._send(200, _NATIVE_PAGE)
            elif path == "/overview":
                self._send(200, _OVERVIEW_PAGE)
            elif path == "/overview-private":
                self._send(200, _NATIVE_PAGE.replace('data-sequence-account="tester"', ""))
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
            if self.path == "/api/auth/login":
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
def _runner(site: Site, browser: str | None, *, idle: float = 60, capacity: int = 4) -> Iterator[TestClient]:
    """启动与生产使用相同 ASGI 接口的浏览器运行器。"""
    config = Settings(
        origin=Origin.from_setting(site.url),
        token=_TOKEN,
        max_sessions=capacity,
        idle_seconds=idle,
        executable_path=browser,
        chromium_sandbox=os.environ.get("BROWSER_CHROMIUM_SANDBOX", "1") == "1",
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
    """通过真实的截图坐标、文字和 Enter 提交测试页面登录表单。"""
    for payload in (
        {"kind": "click", "x": 0.08, "y": 0.07},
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
        assert frame.content.startswith(b"\xff\xd8")
        assert client.get(session + "/state").json()["code"] == "login_required"
        assert client.post(session + "/read", json={"columns": ["名称"]}).json()["code"] == "login_required"
        assert client.post(session + "/overview", headers={"Authorization": ""}).status_code == 401
        assert client.post(session + "/overview").json()["code"] == "login_required"

        _manual_login(client, session)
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
        assert client.delete(session).status_code == 204
        assert client.delete(session).status_code == 204
        assert client.get(session + "/frame").status_code == 404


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
