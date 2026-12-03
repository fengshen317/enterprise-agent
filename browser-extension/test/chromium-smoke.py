"""在独立 Chrome 进程中验证扩展，并可选测试 Windows 原生配对和上传。"""

import argparse
import json
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic
from typing import Any

from playwright.sync_api import CDPSession, Page, expect, sync_playwright

FIXTURE = """<!doctype html>
<meta charset="utf-8">
<title>Sequence 浏览器扩展测试</title>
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


class FixtureHandler(SimpleHTTPRequestHandler):
    """提供扩展端到端测试的假网页和回执接口。"""

    def do_POST(self) -> None:
        """记录测试上传的 JSON，并返回固定回执。"""
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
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
            if data == {"url": url}:
                payload = [
                    {"id": "queued-read", "url": url, "operation": "read", "columns": ["状态", "名称"], "fields": []},
                    {"id": "queued-preview", "url": url, "operation": "fill_preview", "columns": [],
                     "fields": PREVIEW_FIELDS},
                ]
        elif self.path in ("/api/browser/device/tasks/queued-read/result", "/api/browser/device/tasks/queued-preview/result"):
            assert self.headers["Authorization"] == "Bearer synthetic-token"
            payload = {"accepted": True}
        else:
            self.send_error(404)
            return
        self.server.requests.append((self.path, data))
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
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
    parser.add_argument("--native", action="store_true", help="使用 Windows UI Automation 测试工具栏和权限弹窗")
    args = parser.parse_args()

    extension = Path(__file__).resolve().parents[1]
    with TemporaryDirectory(ignore_cleanup_errors=True) as fixture, sync_playwright() as playwright:
        fixture_dir = Path(fixture)
        (fixture_dir / "visible.html").write_text(FIXTURE, encoding="utf-8")
        handler = partial(FixtureHandler, directory=fixture_dir)
        with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            server.requests = []
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                origin = f"http://127.0.0.1:{server.server_port}"
                context = playwright.chromium.launch_persistent_context(
                    user_data_dir=fixture_dir / "profile",
                    executable_path=args.chrome,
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
                        popup.close()
                        processes = session.send("SystemInfo.getProcessInfo")["processInfo"]
                        pid = next(process["id"] for process in processes if process["type"] == "browser")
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
                        action.wait_for_tasks(2)
                        actual_origins = action.evaluate(
                            "chrome.permissions.getAll().then(p => p.origins ?? [])"
                        )
                        assert actual_origins == [pattern]
                        for rejected_pattern in (f"{target_origin}/*", "http://127.0.0.1:80/*"):
                            assert not action.evaluate(
                                f"chrome.permissions.contains({{origins:[{json.dumps(rejected_pattern)}]}})"
                            )
                        assert server.requests[-1] == ("/api/browser/device/tasks", {"url": page.url})
                        visible_tasks = action.evaluate("document.querySelector('#task-list').textContent")
                        assert target_origin in visible_tasks and "读取表格列" in visible_tasks
                        assert "预览表单填写" in visible_tasks and "token=" not in visible_tasks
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
                        action.wait_for_tasks(1)
                        action.click("#task-list li:first-child button")
                        action.wait_for_status("表单填写预览已回传。")
                        assert server.requests[-1] == ("/api/browser/device/tasks/queued-preview/result", {
                            "title": "Sequence 浏览器扩展测试",
                            "url": page.url,
                            "fields": PREVIEW_FIELDS,
                        })
                        assert_form_unchanged(page)

                        action.evaluate("document.querySelector('#columns').value = '状态,名称'")
                        action.click("#snapshot")
                        action.wait_for_status("已上传 1 行，快照编号 synthetic-receipt。")
                        assert server.requests[-1] == ("/api/browser/local/snapshot", {
                            "title": "Sequence 浏览器扩展测试",
                            "url": f"{target_origin}/visible.html",
                            "columns": ["状态", "名称"],
                            "rows": [["正常", "试点任务"]],
                        })
                        print(json.dumps({
                            "chrome": browser.version,
                            "native_pairing": True,
                            "connection_check": True,
                            "device_read_and_preview": True,
                            "rejects_changed_tab_url": True,
                            "active_tab_upload": True,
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
                    print(json.dumps({
                        "chrome": browser.version,
                        "mv3_loaded": True,
                        "visible_dom_read": True,
                        "read_only_form_preview": True,
                    }))
                finally:
                    context.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)


if __name__ == "__main__":
    main()
