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
"""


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
                        actual_origins = action.evaluate(
                            "chrome.permissions.getAll().then(p => p.origins ?? [])"
                        )
                        assert actual_origins == [pattern]
                        for rejected_pattern in (f"{target_origin}/*", "http://127.0.0.1:80/*"):
                            assert not action.evaluate(
                                f"chrome.permissions.contains({{origins:[{json.dumps(rejected_pattern)}]}})"
                            )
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
                    print(json.dumps({
                        "chrome": browser.version,
                        "mv3_loaded": True,
                        "visible_dom_read": True,
                    }))
                finally:
                    context.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)


if __name__ == "__main__":
    main()
