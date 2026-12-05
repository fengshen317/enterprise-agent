"""在独立 Chrome 进程中验证扩展，并可选测试 Windows 原生配对和上传。"""

import argparse
import json
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
from typing import Any

from playwright.sync_api import BrowserContext, CDPSession, Page, expect, sync_playwright

FIXTURE = """<!doctype html>
<meta charset="utf-8">
<title>Sequence 浏览器扩展测试</title>
<h1>页面概览测试</h1>
<table>
  <thead><tr><th>名称</th><th>内部备注</th><th>状态</th></tr></thead>
  <tbody><tr><td>试点任务</td><td>不应读取的备注</td><td>
    正常 <span hidden>隐藏值</span><input value="不应读取的表单值">
  </td></tr></tbody>
</table>
<form id="demo-form">
  <label for="task">任务名称<span hidden>无关文案</span></label>
  <input id="task" value="页面原始名称" required minlength="2" maxlength="8">
  <span id="area-label" hidden>区域</span>
  <select id="area" aria-labelledby="area-label">
    <option value="north">北区</option><option value="south">南区</option>
    <option value="blocked" disabled>不可用</option>
  </select>
  <label>备注 <textarea id="notes">页面原始备注</textarea></label>
  <input aria-label="数量" type="number" min="1" max="10" step="2">
  <input aria-label="邮箱" type="email">
  <input aria-label="工单编号" pattern="[A-Z]{2}[0-9]{2}">
  <input aria-label="只读字段" readonly>
  <fieldset disabled><input aria-label="禁用字段"></fieldset>
  <div hidden><input aria-label="隐藏字段"></div>
  <div style="opacity:0"><input aria-label="透明字段"></div>
  <input aria-label="登录口令" type="password" value="原始密码">
  <label for="security">访问令牌</label><input aria-label="内部字段" id="security">
  <input aria-label="连接标识" name="accessToken">
  <input aria-label="验证码字段" autocomplete="one-time-code">
  <input aria-label="附件" type="file">
  <input aria-label="重复名称"><input aria-label="重复名称">
  <button type="submit">保存</button>
</form>
<script>
  window.formEvents = [];
  for (const name of ['beforeinput', 'input', 'change', 'invalid', 'submit', 'focusin']) {
    document.addEventListener(name, (event) => window.formEvents.push(event.type), true);
  }
  new MutationObserver((records) => records.forEach(() => window.formEvents.push('mutation')))
    .observe(document.querySelector('#demo-form'), {attributes: true, childList: true, subtree: true});
</script>
"""

PREVIEW_FIELDS = [
    {"label": "任务名称", "value": "待排程"},
    {"label": "区域", "value": "south"},
    {"label": "备注", "value": ""},
    {"label": "数量", "value": "7"},
    {"label": "工单编号", "value": "AB12"},
]
OVERVIEW_OPT_IN = {"overview_supported": True, "workflow_supported": True}
WORKFLOW_REPORT = """<!doctype html><meta charset="utf-8"><title>早会日报</title>
<div id="signin"><input type="password" aria-label="测试登录">
  <button type="button" onclick="sessionStorage.setItem('logged-in', 'this-tab'); location.reload()">登录</button></div>
<main hidden>
  <button role="tab" onclick="document.querySelector('section').hidden = false">设备运转率</button>
  <section hidden>
    <label for="date">日期</label><input id="date" type="date">
    <table><thead><tr><th>设备</th><th>实际值</th></tr></thead>
    <tbody><tr><td id="name">一号设备</td><td>72%</td></tr></tbody></table>
    <div _echarts_instance_="test" style="width:400px;height:160px"><canvas></canvas></div>
    <button type="button" onclick="document.querySelector('#name').textContent = '二号设备'">下一页</button>
  </section>
</main>
<script>
window.echarts = { getInstanceByDom: () => ({ getOption: () => ({
  xAxis: [{type: 'category', name: '设备', data: ['一号设备', '二号设备']}],
  yAxis: [{axisLabel: {formatter: '{value}%'}}],
  legend: [{selected: {隐藏目标运转率: false}}],
  dataZoom: [{xAxisIndex: [0], startValue: 1, endValue: 1}],
  series: [{type: 'line', name: '目标运转率', data: [75, 80]},
    {type: 'line', name: '隐藏目标运转率', data: [60, 55]}],
}) }) };
</script>
<script>if (sessionStorage.getItem('logged-in') === 'this-tab') {
  document.querySelector('#signin').hidden = true;
  document.querySelector('main').hidden = false;
}</script>"""


class FixtureHandler(SimpleHTTPRequestHandler):
    """提供扩展端到端测试的假网页和回执接口。"""

    def do_GET(self) -> None:
        """用跳转到登录页的测试站点模拟目标页面尚未可用。"""
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/visible.html")
            self.end_headers()
            return
        super().do_GET()

    def do_POST(self) -> None:
        """记录测试上传的 JSON，并返回固定回执。"""
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        status = 200
        if self.path == "/api/browser/pairing/claim":
            assert data == {"code": "synthetic", "name": "Sequence 浏览器扩展"}
            assert "Authorization" not in self.headers
            payload = {"device_id": "synthetic-device", "token": "synthetic-token"}
        elif self.path == "/api/browser/local/snapshot":
            assert self.headers["Authorization"] == "Bearer synthetic-token"
            payload = {"id": "synthetic-receipt"}
        elif self.path == "/api/browser/device/status":
            assert self.headers["Authorization"] == "Bearer synthetic-token"
            assert data == {}
            payload = {"id": "synthetic-device", "name": "Sequence 浏览器扩展", "expires_at": None}
        elif self.path == "/api/browser/device/tasks":
            assert self.headers["Authorization"] == "Bearer synthetic-token"
            url = f"http://localhost:{self.server.server_port}/visible.html?token=synthetic#private"
            payload = []
            if data == {"url": url, **OVERVIEW_OPT_IN}:
                payload = [
                    {"id": "queued-read", "url": url, "operation": "read", "columns": ["状态", "名称"], "fields": []},
                    {"id": "queued-preview", "url": url, "operation": "fill_preview", "columns": [],
                     "fields": PREVIEW_FIELDS},
                    {"id": "queued-overview", "url": url, "operation": "overview", "columns": [], "fields": []},
                ]
        elif self.path.startswith("/api/browser/device/tasks/"):
            assert self.headers["Authorization"] == "Bearer synthetic-token"
            _, _, _, _, _, task_id, action = self.path.split("/")
            if action == "claim":
                assert {key: value for key, value in data.items() if key != "resume_login"} == OVERVIEW_OPT_IN
                route = {
                    "auto-read": "/automatic.html", "auto-preview": "/automatic.html",
                    "auto-redirect": "/redirect", "auto-login": "/visible.html", "auto-revoked": "/automatic.html",
                    "auto-overview": "/automatic.html", "auto-overview-login": "/visible.html",
                    "workflow-first": "/workflow.html", "workflow-tab": "/workflow.html",
                    "workflow-filter": "/workflow.html", "workflow-page": "/workflow.html",
                    "workflow-chart": "/workflow.html",
                }
                if task_id not in route:
                    status = 409
                    payload = {}
                else:
                    operation = {
                        "auto-preview": "fill_preview", "auto-overview": "overview", "auto-overview-login": "overview",
                    }.get(task_id, "read")
                    payload = {
                        "id": task_id, "url": f"http://localhost:{self.server.server_port}{route[task_id]}",
                        "operation": operation,
                        "columns": ["状态", "名称"] if operation == "read" else [],
                        "fields": PREVIEW_FIELDS if operation == "fill_preview" else [],
                    }
                    workflow = {
                        "workflow-first": (1, None),
                        "workflow-tab": (2, {"kind": "click", "label": "设备运转率"}),
                        "workflow-filter": (3, {"kind": "filter", "label": "日期", "value": "2026-12-03"}),
                        "workflow-page": (4, {"kind": "click", "label": "下一页"}),
                        "workflow-chart": (5, None),
                    }.get(task_id)
                    if workflow:
                        payload.update(operation="workflow", columns=[], workflow_id="test-workflow",
                                       workflow_step=workflow[0], action=workflow[1])
                    if task_id == "workflow-chart":
                        payload["table_focus"] = ["目标运转率"]
            else:
                assert action in ("result", "defer")
                payload = {"accepted": True}
        else:
            self.send_error(404)
            return
        self.server.requests.append((self.path, data))
        if self.path == "/api/browser/device/tasks/auto-revoked/claim":
            assert self.server.release_claim.wait(timeout=8)
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def invoke_browser_button(pid: int, labels: tuple[str, ...], *, prefix: bool = False) -> None:
    """只在本次测试启动的 Chrome 进程中点击浏览器控件。"""
    import comtypes.client
    import ctypes
    import win32api
    import win32con
    import win32gui
    import win32process

    uia = comtypes.client.GetModule("UIAutomationCore.dll")
    automation = comtypes.client.CreateObject(uia.CUIAutomation, interface=uia.IUIAutomation)
    ctypes.windll.user32.SetProcessDPIAware()
    windows: list[int] = []
    win32gui.EnumWindows(
        lambda win, _: windows.append(win)
        if win32process.GetWindowThreadProcessId(win)[1] == pid and win32gui.IsWindowVisible(win)
        else None,
        None,
    )
    for win in windows:
        root = automation.ElementFromHandle(win)
        buttons = root.FindAll(4, automation.CreatePropertyCondition(30003, 50000))
        for index in range(buttons.Length):
            button = buttons.GetElement(index)
            if button.CurrentName in labels or (prefix and button.CurrentName.startswith(labels)):
                if prefix:
                    bounds = button.CurrentBoundingRectangle
                    x = (bounds.left + bounds.right) // 2
                    y = (bounds.top + bounds.bottom) // 2
                    cx, cy = win32gui.ScreenToClient(win, (x, y))
                    location = win32api.MAKELONG(cx, cy)
                    win32gui.PostMessage(win, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, location)
                    win32gui.PostMessage(win, win32con.WM_LBUTTONUP, 0, location)
                    return
                invoke = button.GetCurrentPattern(10000)
                expand = button.GetCurrentPattern(10005)
                legacy = button.GetCurrentPattern(10018)
                if invoke:
                    invoke.QueryInterface(uia.IUIAutomationInvokePattern).Invoke()
                    return
                if legacy:
                    legacy.QueryInterface(uia.IUIAutomationLegacyIAccessiblePattern).DoDefaultAction()
                    return
                if expand:
                    expand.QueryInterface(uia.IUIAutomationExpandCollapsePattern).Expand()
                    return
    raise AssertionError(f"测试窗口找不到按钮 {labels!r}")


class ActionPopup:
    """通过 Chrome 调试协议操作工具栏弹出页。"""

    def __init__(self, session: CDPSession, page: Page, extension_url: str) -> None:
        """连接 Chrome 已打开的工具栏弹出页。"""
        self.session = session
        self.page = page
        self.messages: dict[int, dict[str, Any]] = {}
        self.sequence = 0
        deadline = monotonic() + 5
        while monotonic() < deadline:
            targets = session.send("Target.getTargets")["targetInfos"]
            found = next((target for target in targets if target["url"] == extension_url + "/popup.html"), None)
            if found:
                self.popup_session = session.send("Target.attachToTarget", {"targetId": found["targetId"]})["sessionId"]
                session.on("Target.receivedMessageFromTarget", self.receive)
                return
            page.wait_for_timeout(50)
        raise AssertionError("Chrome 未打开扩展弹出页")

    def receive(self, event: dict[str, Any]) -> None:
        """记录本弹出页的协议回执。"""
        if event["sessionId"] == self.popup_session:
            message = json.loads(event["message"])
            if "id" in message:
                self.messages[message["id"]] = message

    def send(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """向弹出页发送 CDP 请求并等待对应响应。"""
        self.sequence += 1
        self.session.send("Target.sendMessageToTarget", {
            "sessionId": self.popup_session,
            "message": json.dumps({"id": self.sequence, "method": method, "params": params}),
        })
        deadline = monotonic() + 5
        while monotonic() < deadline:
            if self.sequence in self.messages:
                response = self.messages.pop(self.sequence)
                assert "error" not in response, response
                return response["result"]
            self.page.wait_for_timeout(20)
        raise AssertionError(f"弹出页没有回应 {method}")

    def evaluate(self, expression: str) -> Any:
        """在隔离测试弹出页设置表单或读取测试状态。"""
        result = self.send("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True})
        assert "exceptionDetails" not in result, result
        return result["result"].get("value")

    def click(self, selector: str) -> None:
        """通过 Chromium 的输入事件向弹出页发出可信点击。"""
        deadline = monotonic() + 5
        while monotonic() < deadline:
            if self.evaluate(f"document.querySelector({json.dumps(selector)})?.matches(':enabled')"):
                break
            self.page.wait_for_timeout(25)
        else:
            raise AssertionError(f"扩展弹出页按钮尚未启用 {selector}")
        x, y = self.evaluate(
            f"(() => {{const r = document.querySelector({json.dumps(selector)}).getBoundingClientRect();"
            "return [r.x + r.width / 2, r.y + r.height / 2];})()"
        )
        for event in ("mousePressed", "mouseReleased"):
            self.send("Input.dispatchMouseEvent", {"type": event, "x": x, "y": y, "button": "left", "clickCount": 1})

    def wait_for_status(self, text: str) -> None:
        """等待弹出页报告预期的用户可见结果。"""
        deadline = monotonic() + 5
        while monotonic() < deadline:
            status = self.evaluate("document.querySelector('#status').textContent")
            if status == text:
                return
            self.page.wait_for_timeout(50)
        raise AssertionError(f"预期弹出页状态 {text!r}，实际 {status!r}")

    def wait_for_tasks(self, count: int) -> None:
        """等待弹出页显示与当前标签页匹配的任务。"""
        deadline = monotonic() + 5
        while monotonic() < deadline:
            if self.evaluate("document.querySelectorAll('#task-list button:enabled').length") == count:
                return
            self.page.wait_for_timeout(50)
        raise AssertionError(f"弹出页未显示 {count} 个可执行的问答任务")


def assert_form_unchanged(page: Page) -> None:
    """确认预览没有写入页面已有值或触发页面表单事件。"""
    assert page.locator("#task").input_value() == "页面原始名称"
    assert page.locator("#area").input_value() == "north"
    assert page.locator("#notes").input_value() == "页面原始备注"
    assert page.evaluate("window.formEvents") == []


def verify_form_preview(page: Page, extension: Path) -> None:
    """使用真实控件验证名称匹配、浏览器约束和页面无副作用。"""
    function = (extension / "preview-form.mjs").read_text(encoding="utf-8").replace(
        "export function previewActiveForm", "function previewActiveForm", 1,
    )
    evaluate_preview = f"""(input) => {{
      {function}
      return previewActiveForm(input.url, input.fields, {{titleCharacters: 240}});
    }}"""
    assert page.evaluate(evaluate_preview, {"url": page.url, "fields": PREVIEW_FIELDS}) == {
        "preview": {"title": "Sequence 浏览器扩展测试", "fields": PREVIEW_FIELDS},
    }
    assert "error" in page.evaluate(evaluate_preview, {"url": page.url + "2", "fields": PREVIEW_FIELDS})
    for label, value in (
        ("任务名称", ""), ("任务名称", "字"), ("任务名称", "字" * 9), ("区域", "blocked"), ("数量", "2"),
        ("数量", "11"), ("邮箱", "invalid"), ("工单编号", "AB123"), ("只读字段", "内容"),
        ("禁用字段", "内容"), ("隐藏字段", "内容"), ("透明字段", "内容"), ("登录口令", "内容"),
        ("连接标识", "内容"), ("验证码字段", "内容"), ("附件", "内容"), ("重复名称", "内容"), ("内部字段", "内容"),
    ):
        fields = [{"label": label, "value": value}]
        assert "error" in page.evaluate(evaluate_preview, {"url": page.url, "fields": fields}), fields
    assert_form_unchanged(page)


def verify_page_overview(page: Page, extension: Path) -> None:
    """在 Chromium 验证正文、表头、排除规则、Unicode 限制和登录识别。"""
    function = (extension / "read-overview.mjs").read_text(encoding="utf-8").replace(
        "export function collectPageOverview", "function collectPageOverview", 1,
    )
    collect = f"""(input) => {{
      {function}
      return collectPageOverview(input.url, {{
        urlCharacters: 2048, titleCharacters: 240, textCharacters: 8000, tables: 10,
        headersPerTable: 20, headerCharacters: 80, totalHeaderCharacters: 4000, ...input.limits,
      }});
    }}"""
    assert page.evaluate(collect, {"url": page.url + "other"}) == {"error": "target_unavailable"}
    assert page.evaluate(collect, {"url": page.url}) == {"error": "login_required"}
    page.set_content("""
      <title>示例概览</title><aside>非正文</aside>
      <main>
        <h1>今天的<strong>公告</strong></h1>
        <p>滚动区域会显示提示<br>可以继续阅读。</p>
        <p hidden>隐藏文字</p><p aria-hidden="true">无障碍隐藏文字</p>
        <p style="opacity:0">透明文字</p>
        <p style="position:absolute; clip:rect(0px, 0px, 0px, 0px)">裁剪文字</p>
        <div style="height:0; overflow:hidden">折叠区域文字</div>
        <details><summary>附录</summary><p>未展开的文字</p></details>
        <div contenteditable>编辑区文字</div><div role="textbox">模拟控件文字</div>
        <textarea>字段默认内容</textarea><button>控件文字</button>
        <input type="password" value="隐藏密码" hidden>
        <iframe srcdoc="<p>子页文字</p>"></iframe>
        <table><thead><tr><th>产品</th><th hidden>隐藏表头</th><th>价格</th></tr></thead>
          <tbody><tr><th>隐式行数据</th><td>单元数据</td></tr></tbody>
        </table>
        <div role="grid"><div role="row"><div role="columnheader">地区</div>
          <div role="gridcell">不读取的记录</div></div></div>
        <div data-sequence-read-table="隐藏列"><div data-sequence-read-row>标记表格行</div></div>
      </main>
    """)
    result = page.evaluate(collect, {"url": page.url})
    assert result == {"overview": {
        "url": page.url, "title": "示例概览", "text": "今天的公告 滚动区域会显示提示 可以继续阅读。 附录",
        "table_headers": [["产品", "价格"], ["地区"]], "truncated": False,
    }}, result

    page.set_content("<title>📘" + "页" * 240 + "</title><p>" + "😀" * 8001 + "</p>")
    result = page.evaluate(collect, {"url": page.url})["overview"]
    assert result["text"] == "😀" * 8000
    assert result["title"] == "📘" + "页" * 239
    assert result["truncated"] is True
    columns = "".join("<th>" + "😀" * 81 + "</th>" for _ in range(21))
    page.set_content(("<table><tr>" + columns + "</tr></table>") * 11)
    result = page.evaluate(collect, {"url": page.url})["overview"]
    assert result["table_headers"] == [["😀" * 80] * 20] * 2 + [["😀" * 80] * 10]
    assert result["truncated"] is True
    page.set_content("<table><tr><th>表头</th></tr></table>" * 11)
    result = page.evaluate(collect, {"url": page.url})["overview"]
    assert result["table_headers"] == [["表头"]] * 10
    assert result["truncated"] is True


BRIDGE_REQUEST = """({type, taskId, milliseconds}) => new Promise((resolve) => {
  const requestId = crypto.randomUUID();
  const onMessage = ({data}) => {
    if (data?.channel !== 'sequence-browser-bridge-response' || data.requestId !== requestId) return;
    clearTimeout(timeout);
    window.removeEventListener('message', onMessage);
    resolve(type === 'status' ? [data.autoEnabled, data.status, data.overviewSupported] : [data.autoEnabled, data.status]);
  };
  const timeout = setTimeout(() => {
    window.removeEventListener('message', onMessage);
    resolve(null);
  }, milliseconds);
  window.addEventListener('message', onMessage);
  window.postMessage({channel: 'sequence-browser-bridge', type, requestId, taskId}, location.origin);
})"""


def verify_automatic_access(
    context: BrowserContext, extension_url: str, pid: int,
    server: ThreadingHTTPServer, origin: str, target_origin: str, pattern: str,
) -> None:
    """通过可信点击授予和撤销网站权限，验证动态桥及任务领取。"""
    sequence = context.new_page()
    sequence.goto(f"{origin}/visible.html")
    args = {"type": "status", "milliseconds": 3000}
    assert sequence.evaluate(BRIDGE_REQUEST, args) == [False, "unavailable", True]
    controls = context.new_page()
    controls.goto(f"{extension_url}/popup.html")
    allow_button = controls.get_by_role("button", name="允许访问所有网站")
    expect(allow_button).to_be_enabled()
    allow_button.evaluate("(button) => button.click()")
    assert controls.evaluate("chrome.permissions.getAll().then(p => p.origins)") == [pattern]
    allow_button.click()
    controls.wait_for_timeout(500)
    invoke_browser_button(pid, ("允许", "Allow"))
    expect(controls.locator("#status")).to_have_text("已允许访问所有网站。")
    assert set(controls.evaluate("chrome.permissions.getAll().then(p => p.origins)")) == {
        pattern, "http://*/*", "https://*/*",
    }
    assert controls.evaluate(
        "chrome.scripting.getRegisteredContentScripts().then(s => s.map(x => [x.matches, x.allFrames]))",
    ) == [[[pattern], False]]
    assert sequence.evaluate(BRIDGE_REQUEST, args) == [True, "ready", True]

    unrelated = context.new_page()
    unrelated.goto(f"{target_origin}/automatic.html?unrelated")
    assert unrelated.evaluate(BRIDGE_REQUEST, {**args, "milliseconds": 400}) is None
    before = len(context.pages)
    args = {"type": "run", "milliseconds": 8000}
    assert sequence.evaluate(BRIDGE_REQUEST, {**args, "taskId": "auto-read"}) == [True, "done"]
    target_url = f"{target_origin}/automatic.html"
    assert len(context.pages) == before + 1
    assert server.requests[-2:] == [
        ("/api/browser/device/tasks/auto-read/claim", OVERVIEW_OPT_IN),
        ("/api/browser/device/tasks/auto-read/result", {
            "title": "Sequence 浏览器扩展测试", "url": target_url, "columns": ["状态", "名称"],
            "rows": [["正常", "试点任务"]],
        }),
    ]
    assert sequence.evaluate(BRIDGE_REQUEST, {**args, "taskId": "auto-preview"}) == [True, "done"]
    assert len(context.pages) == before + 1
    page = next(candidate for candidate in context.pages if candidate.url == target_url)
    assert_form_unchanged(page)

    assert sequence.evaluate(BRIDGE_REQUEST, {**args, "taskId": "auto-overview"}) == [True, "done"]
    path, overview = server.requests[-1]
    assert path == "/api/browser/device/tasks/auto-overview/result"
    assert overview["url"] == target_url
    assert overview["table_headers"] == [["名称", "内部备注", "状态"]]
    assert overview["text"].startswith("页面概览测试") and "试点任务" not in overview["text"]
    assert overview["truncated"] is False

    for task_id, reason in (
        ("auto-redirect", "login_required"), ("auto-login", "login_required"), ("auto-overview-login", "login_required"),
    ):
        assert sequence.evaluate(BRIDGE_REQUEST, {**args, "taskId": task_id}) == [True, "waiting"]
        assert server.requests[-2:] == [
            (f"/api/browser/device/tasks/{task_id}/claim", OVERVIEW_OPT_IN),
            (f"/api/browser/device/tasks/{task_id}/defer", {"reason": reason}),
        ], server.requests[-2:]
    assert sequence.evaluate(BRIDGE_REQUEST, {**args, "taskId": "auto-conflict"}) == [True, "waiting"]
    assert server.requests[-1] == ("/api/browser/device/tasks/auto-conflict/claim", OVERVIEW_OPT_IN)

    assert sequence.evaluate(BRIDGE_REQUEST, {**args, "taskId": "workflow-first"}) == [True, "waiting"]
    assert server.requests[-1] == (
        "/api/browser/device/tasks/workflow-first/defer", {"reason": "login_required"},
    )
    report = next(page for page in context.pages if page.url == f"{target_origin}/workflow.html")
    assert sequence.evaluate(BRIDGE_REQUEST, {**args, "type": "focus", "taskId": "workflow-first"}) == [True, "ready"]
    assert sequence.evaluate(BRIDGE_REQUEST, {**args, "type": "resume", "taskId": "workflow-first"}) == [True, "waiting"]
    report.get_by_role("button", name="登录").click()
    expect(report.get_by_role("tab", name="设备运转率")).to_be_visible()
    assert sequence.evaluate(BRIDGE_REQUEST, {**args, "type": "resume", "taskId": "workflow-first"}) == [True, "done"]
    before = len(context.pages)
    for task_id in ("workflow-tab", "workflow-filter", "workflow-page"):
        assert sequence.evaluate(BRIDGE_REQUEST, {**args, "taskId": task_id}) == [True, "done"]
    assert len(context.pages) == before
    assert report.locator("#date").input_value() == "2026-12-03"
    assert report.locator("#name").inner_text() == "二号设备"
    assert server.requests[-1][1]["tables"][0]["rows"] == [["二号设备", "72%"]]
    assert sequence.evaluate(BRIDGE_REQUEST, {**args, "taskId": "workflow-chart"}) == [True, "done"]
    assert len(context.pages) == before
    chart = server.requests[-1][1]["tables"][0]
    assert chart["columns"] == ["设备", "目标运转率"]
    assert chart["rows"] == [["二号设备", "80%"]]

    sequence.evaluate(
        f"(args) => {{ window.pendingAutomaticRequest = ({BRIDGE_REQUEST})(args); }}",
        {**args, "taskId": "auto-revoked"},
    )
    deadline = monotonic() + 3
    while server.requests[-1][0] != "/api/browser/device/tasks/auto-revoked/claim" and monotonic() < deadline:
        sequence.wait_for_timeout(25)
    assert server.requests[-1] == ("/api/browser/device/tasks/auto-revoked/claim", OVERVIEW_OPT_IN)
    before = len(context.pages)
    controls.get_by_role("button", name="关闭所有网站访问").click()
    expect(controls.locator("#status")).to_have_text("已关闭所有网站访问。")
    assert controls.evaluate("chrome.permissions.getAll().then(p => p.origins)") == [pattern]
    server.release_claim.set()
    assert sequence.evaluate("window.pendingAutomaticRequest") == [False, "waiting"]
    assert len(context.pages) == before
    assert server.requests[-1] == ("/api/browser/device/tasks/auto-revoked/defer", {"reason": "page_not_ready"})
    controls.locator("#connection").click()
    expect(controls.locator("#status")).to_have_text("设备已连接。")
    before_requests = len(server.requests)
    assert sequence.evaluate(BRIDGE_REQUEST, {**args, "taskId": "auto-read"}) == [False, "unavailable"]
    assert len(server.requests) == before_requests


def main() -> None:
    """加载真实 MV3 扩展并验证服务权限缺省关闭和实际布局文本。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "chrome",
        nargs="?",
        default=Path("C:/Program Files/Google/Chrome/Application/chrome.exe"),
        type=Path,
        help="Chrome 可执行文件",
    )
    parser.add_argument("--edge", action="store_true", help="使用本机默认安装路径的 Edge")
    parser.add_argument("--native", action="store_true", help="使用 Windows UI Automation 测试工具栏和权限弹窗")
    args = parser.parse_args()
    executable = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe") if args.edge else args.chrome

    extension = Path(__file__).resolve().parents[1]
    with TemporaryDirectory(ignore_cleanup_errors=True) as fixture, sync_playwright() as playwright:
        fixture_dir = Path(fixture)
        (fixture_dir / "visible.html").write_text(FIXTURE, encoding="utf-8")
        automatic = "\n".join(line for line in FIXTURE.splitlines() if 'type="password"' not in line)
        (fixture_dir / "automatic.html").write_text(automatic, encoding="utf-8")
        (fixture_dir / "workflow.html").write_text(WORKFLOW_REPORT, encoding="utf-8")
        handler = partial(FixtureHandler, directory=fixture_dir)
        with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            server.requests = []
            server.release_claim = Event()
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                origin = f"http://127.0.0.1:{server.server_port}"
                context = playwright.chromium.launch_persistent_context(
                    user_data_dir=fixture_dir / "profile",
                    executable_path=executable,
                    headless=not args.native,
                    timeout=12000,
                    args=["--enable-unsafe-extension-debugging"],
                    ignore_default_args=["--disable-extensions", "--disable-component-extensions-with-background-pages"],
                )
                try:
                    browser = context.browser
                    assert browser is not None
                    session = browser.new_browser_cdp_session()
                    extension_id = session.send("Extensions.loadUnpacked", {"path": str(extension)})["id"]
                    extension_url = f"chrome-extension://{extension_id}"

                    popup = context.new_page()
                    errors: list[str] = []
                    popup.on("pageerror", lambda error: errors.append(error.message))
                    popup.goto(f"{extension_url}/popup.html")
                    expect(popup.locator("#pair")).to_be_enabled()
                    expect(popup.locator("#snapshot")).to_be_disabled()
                    assert popup.evaluate("() => chrome.runtime.getManifest().manifest_version") == 3
                    assert popup.evaluate("() => chrome.permissions.getAll().then(p => p.origins ?? [])") == []
                    pattern = popup.evaluate(
                        "async (origin) => (await import('./settings.mjs')).parseServer(origin).pattern", origin
                    )
                    assert not popup.evaluate("(pattern) => chrome.permissions.contains({origins:[pattern]})", pattern)
                    assert not errors, errors

                    page = context.new_page()
                    target_origin = f"http://localhost:{server.server_port}"
                    page.goto(f"{target_origin}/visible.html?token=synthetic#private")
                    if args.native:
                        processes = session.send("SystemInfo.getProcessInfo")["processInfo"]
                        pid = next(process["id"] for process in processes if process["type"] == "browser")
                        if args.edge:
                            # 隔离 Edge 默认收起扩展图标，直接加载同一扩展页测试浏览器权限弹窗。
                            popup.bring_to_front()
                            popup.locator("#server").fill(origin)
                            popup.locator("#code").fill("synthetic")
                            popup.locator("#pair").click()
                            popup.wait_for_timeout(500)
                            invoke_browser_button(pid, ("允许", "Allow"))
                            expect(popup.locator("#status")).to_have_text("设备已配对。")
                            verify_automatic_access(context, extension_url, pid, server, origin, target_origin, pattern)
                            print(json.dumps({"edge": browser.version, "automatic_host_permission_round_trip": True}))
                            return
                        popup.close()
                        page.bring_to_front()
                        invoke_browser_button(pid, ("Sequence 浏览器只读助手\n",), prefix=True)
                        action = ActionPopup(session, page, extension_url)
                        action.evaluate(
                            f"document.querySelector('#server').value = {json.dumps(origin)};"
                            "document.querySelector('#code').value = 'synthetic';"
                        )
                        action.click("#pair")
                        page.wait_for_timeout(500)
                        invoke_browser_button(pid, ("允许", "Allow"))
                        deadline = monotonic() + 5
                        while not server.requests and monotonic() < deadline:
                            page.wait_for_timeout(50)
                        assert server.requests and server.requests[0][0] == "/api/browser/pairing/claim"
                        page.bring_to_front()
                        invoke_browser_button(pid, ("Sequence 浏览器只读助手\n",), prefix=True)
                        action = ActionPopup(session, page, extension_url)
                        action.wait_for_status("设备已配对。")
                        action.wait_for_tasks(3)
                        actual_origins = action.evaluate(
                            "chrome.permissions.getAll().then(p => p.origins ?? [])"
                        )
                        assert actual_origins == [pattern]
                        for rejected_pattern in (f"{target_origin}/*", "http://127.0.0.1:80/*"):
                            assert not action.evaluate(
                                f"chrome.permissions.contains({{origins:[{json.dumps(rejected_pattern)}]}})"
                            )
                        assert server.requests[-1] == ("/api/browser/device/tasks", {"url": page.url, **OVERVIEW_OPT_IN})
                        visible_tasks = action.evaluate("document.querySelector('#task-list').textContent")
                        assert target_origin in visible_tasks and "读取表格列" in visible_tasks
                        assert "预览表单填写" in visible_tasks and "读取页面概览" in visible_tasks
                        assert "token=" not in visible_tasks
                        action.evaluate("document.querySelector('#task-list button').click()")
                        assert not any(path.endswith("/result") for path, _ in server.requests)

                        action.click("#connection")
                        action.wait_for_status("设备已连接。")
                        assert server.requests[-1] == ("/api/browser/device/status", {})

                        original_url = page.url
                        page.evaluate("history.replaceState(null, '', '?token=other#private')")
                        assert page.url != original_url
                        action.click("#task-list li:first-child button")
                        action.wait_for_status("当前页面已切换，请在目标页面重新打开扩展。")
                        assert not any(path.endswith("/result") for path, _ in server.requests)
                        page.evaluate("(url) => history.replaceState(null, '', url)", original_url)

                        action.click("#task-list li:first-child button")
                        action.wait_for_status("已回传 1 行。")
                        assert server.requests[-1] == ("/api/browser/device/tasks/queued-read/result", {
                            "title": "Sequence 浏览器扩展测试",
                            "url": page.url,
                            "columns": ["状态", "名称"],
                            "rows": [["正常", "试点任务"]],
                        })
                        action.wait_for_tasks(2)
                        action.click("#task-list li:first-child button")
                        action.wait_for_status("表单填写预览已回传。")
                        assert server.requests[-1] == ("/api/browser/device/tasks/queued-preview/result", {
                            "title": "Sequence 浏览器扩展测试",
                            "url": page.url,
                            "fields": PREVIEW_FIELDS,
                        })
                        assert_form_unchanged(page)

                        action.wait_for_tasks(1)
                        action.click("#task-list li:first-child button")
                        action.wait_for_status("请登录目标网站后手动执行。")
                        assert server.requests[-1][0] == "/api/browser/device/tasks/queued-preview/result"
                        page.add_style_tag(content='input[type="password"] { display: none }')
                        action.click("#task-list li:first-child button")
                        action.wait_for_status("页面概览已回传。")
                        path, overview = server.requests[-1]
                        assert path == "/api/browser/device/tasks/queued-overview/result"
                        assert overview["url"] == page.url
                        assert overview["table_headers"] == [["名称", "内部备注", "状态"]]
                        assert overview["text"].startswith("页面概览测试") and "试点任务" not in overview["text"]
                        assert overview["truncated"] is False

                        action.evaluate("document.querySelector('#columns').value = '状态,名称'")
                        action.click("#snapshot")
                        action.wait_for_status("已上传 1 行，快照编号 synthetic-receipt。")
                        assert server.requests[-1] == ("/api/browser/local/snapshot", {
                            "title": "Sequence 浏览器扩展测试",
                            "url": f"{target_origin}/visible.html",
                            "columns": ["状态", "名称"],
                            "rows": [["正常", "试点任务"]],
                        })
                        verify_automatic_access(context, extension_url, pid, server, origin, target_origin, pattern)
                        print(json.dumps({
                            "chrome": browser.version,
                            "native_pairing": True,
                            "connection_check": True,
                            "device_read_and_preview": True,
                            "device_page_overview": True,
                            "rejects_changed_tab_url": True,
                            "active_tab_upload": True,
                            "automatic_host_permission_round_trip": True,
                        }))
                        return
                    script = (extension / "read-table.mjs").read_text(encoding="utf-8")
                    function = script.replace("export function readActiveTable", "function readActiveTable", 1)
                    payload = {
                        "url": page.url,
                        "columns": ["状态", "名称"],
                        "limits": {
                            "rows": 100,
                            "columnCharacters": 80,
                            "cellCharacters": 500,
                            "totalCharacters": 20000,
                            "titleCharacters": 240,
                            "urlCharacters": 2048,
                        },
                    }
                    result = page.evaluate(
                        f"(input) => {{ {function}; return readActiveTable(input.url, input.columns, input.limits); }}",
                        payload,
                    )
                    assert result == {
                        "snapshot": {
                            "title": "Sequence 浏览器扩展测试",
                            "url": f"{target_origin}/visible.html",
                            "columns": ["状态", "名称"],
                            "rows": [["正常", "试点任务"]],
                        },
                        "truncated": False,
                    }, result
                    verify_form_preview(page, extension)
                    verify_page_overview(page, extension)
                    print(json.dumps({
                        "chrome": browser.version,
                        "mv3_loaded": True,
                        "visible_dom_read": True,
                        "read_only_form_preview": True,
                        "read_only_page_overview": True,
                    }))
                finally:
                    context.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)


if __name__ == "__main__":
    main()
