"""在真实问答图和 PostgreSQL 中验证浏览器执行端选择及任务续接。"""

import json
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import delete, select

from app.agents.provider import DeepSeekProvider
from app.core.errors import ApplicationError
from app.models.browser import BrowserRecord
from app.models.identity import Workspace
from app.services.browser_read import BrowserReadService
from app.services.browser_tasks import direct_browser_overview_url, requested_browser_mode, user_named_browser_page
from tests.auth_helpers import add_identity
from tests.test_chat_agent_integration import response
from tests.test_chat_integration import ControlledProvider, new_conversation, settled, submit
from tests.test_chat_integration import chat as chat


@pytest.mark.parametrize(("text", "mode"), [
    ("用本地浏览器读取", "local"), ("请通过远端浏览器执行", "cloud"),
    ("云端执行即可", "cloud"), ("你决定用本地还是远端", None), ("读取这个网页", None),
    ("别用本地，用远端浏览器读取", "cloud"),
])
def test_browser_execution_mode_from_user_text(text: str, mode: str | None) -> None:
    """没有明确方向时等待用户选择，识别用户明确给出的执行位置。"""
    assert requested_browser_mode(text) == mode


@pytest.mark.parametrize(("message", "confirmed"), [
    ("请打开 https://example.test/orders?period=week，读取公司。", True),
    ("请打开 [订单](https://example.test/orders?period=week)。", True),
    ("请打开 https://example.test/orders?period=month。", False),
    ("请打开 https://example.test/orders?period=week#other。", False),
    ("请打开上次看的网页。", False),
    ("请打开https://example.test/orders?period=week这个网站", True),
    ("请打开https://example.test/orders?period=week看看订单", True),
    ("https://example.test/orders?period=week能读取页面数据吗", True),
    ("请打开 <https://example.test/orders?period=week这个网站>。", False),
    ("请打开 https://example.test/orders?period=week路线图。", False),
])
def test_browser_automatic_target_requires_user_page(message: str, confirmed: bool) -> None:
    """全站授权仍由实际用户提供的地址限定每次自动导航。"""
    assert user_named_browser_page("https://example.test/orders?period=week", [message]) is confirmed


@pytest.mark.parametrize(("message", "bound"), [
    ("https://example.test/#/overview/index", True),
    ("帮我看下https://example.test/#/overview/index这个网站", True),
    ("请用本地浏览器看看 https://example.test/#/overview/index。", True),
    ("<https://example.test/#/overview/index>", True),
    ("https://example.test/#/overview/index，帮我统计本月数据", False),
    ("请从 https://example.test/#/overview/index 读取公司列", False),
    ("比较 https://example.test/ 和 https://other.test/", False),
    ("帮我看下上次发的网页", False),
])
def test_url_only_runs_take_the_direct_overview_path(message: str, bound: bool) -> None:
    """仅匹配用户明确给的单个目标，不替复杂问题决定下一步。"""
    assert direct_browser_overview_url(message) == ("https://example.test/#/overview/index" if bound else None)


@pytest.mark.integration
@pytest.mark.parametrize(("mode", "operation", "explicit", "named_url"), [
    ("local", "read", False, True), ("local", "fill_preview", True, True),
    ("local", "fill_preview", True, False),
    ("cloud", "read", True, True), ("cloud", "fill_preview", False, True),
    ("local", "overview", False, True), ("local", "overview", True, True),
    ("cloud", "overview", True, True),
])
async def test_browser_task_sdk_and_resume(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider], monkeypatch: pytest.MonkeyPatch,
    mode: str, operation: str, explicit: bool, named_url: bool,
) -> None:
    """同一问答内跨刷新选端和等待登录，再用核对后的结果继续原任务。"""
    from langchain_deepseek import ChatDeepSeek

    app, client, _ = chat
    scope = app.state.test_scope
    runtime = app.state.chat_runtime
    settings = runtime.settings.model_copy(update={
        "deepseek_api_key": SecretStr("test-only"),
        "browser_pilot_enabled": True,
        "browser_allowed_origin": "https://example.test",
        "browser_runner_url": "http://unused-runner.test",
        "browser_runner_token": SecretStr("runtime-test-only"),
    })
    runtime.settings = settings
    runtime.provider = DeepSeekProvider(settings)
    app.state.browser_read_service.settings = settings

    overview = operation == "overview"
    target = "https://example.test/orders?period=week" + ("#/overview/index" if overview else "")
    display_url = "https://example.test/orders"
    result_value = "测试公司"
    fields = [{"label": "公司", "value": result_value}]
    read = operation == "read"
    tool_args = {"operation": operation, "url": target, "columns": ["公司"]} if read else {
        "operation": operation, "url": target, "fields": fields,
    }
    goal = ("请用本地浏览器 " if mode == "local" else "请用远端浏览器 ") if explicit else ""
    if overview:
        goal += f"帮我看下{target}这个网站" if explicit else target
        tool_args = {"url": target + ("这个网站" if explicit else "")}
    else:
        goal += f"{'读取公司列' if read else '填写公司为测试公司并预览'} {target if named_url else '原来那个页面'}"
    direct_overview = overview and mode == "local"
    needs_clarification = overview and mode == "cloud"
    if needs_clarification:
        goal += "，帮我按分公司汇总"
    model_calls = 0
    runner_actions = 0
    followup = "要汇总哪家分公司？"
    if overview:
        result_data = {"text": "今日数据来自测试公司。", "table_headers": [["公司", "状态"]], "truncated": False}
    else:
        result_data = {"columns": ["公司"], "rows": [[result_value]]} if read else {"fields": fields}

    async def transport(request: httpx.Request) -> httpx.Response:
        """以受控模型回执覆盖真实工具装配和原对话上下文。"""
        nonlocal model_calls
        model_calls += 1
        body = json.loads(request.content)
        tools = {item["function"]["name"] for item in body["tools"]}
        if model_calls == 1 and not direct_overview:
            assert "run_browser_task" in tools
            return response(name="run_browser_task", arguments=tool_args)
        latest = body["messages"][-1]["content"]
        assert goal in latest and "已核验浏览器任务" in latest and result_value in latest
        if model_calls == (1 if direct_overview else 2):
            assert "run_browser_task" not in tools
            if needs_clarification:
                assert "处理页面概览" in latest and "ask_user" in tools
                return response(name="ask_user", arguments={
                    "question": followup, "mode": "single", "options": ["华东", "华南"],
                    "reason": "页面没有指定需要汇总的分公司。",
                })
        else:
            assert needs_clarification and model_calls == 3 and "华东" in latest
        return response("已根据浏览器任务结果完成原问题。")

    def model(**kwargs: Any) -> ChatDeepSeek:
        """只替换供应商 HTTP 传输。"""
        return ChatDeepSeek(**kwargs, http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(transport)))

    async def runner(
        service: BrowserReadService, method: str, path: str, *, body: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """模拟远端先要求登录，再返回实际页面的结果。"""
        nonlocal runner_actions
        assert mode == "cloud" and method == "POST" and body is not None
        if path == "/sessions":
            assert body["url"] == target
            return httpx.Response(200, json={"title": "订单"})
        if overview:
            assert path.endswith("/overview") and body == {}
        else:
            assert path.endswith("/read" if read else "/preview")
            assert body == ({"columns": ["公司"]} if read else {"fields": fields})
        runner_actions += 1
        if runner_actions == 1:
            raise ApplicationError("BROWSER_PAGE_NOT_READY", "请在实时画面完成登录", 409)
        if overview:
            return httpx.Response(200, json={"url": target, "title": "订单", **result_data})
        return httpx.Response(200, json={"url": display_url, "title": "订单", "account": "user", **result_data})

    monkeypatch.setattr("langchain_deepseek.ChatDeepSeek", model)
    monkeypatch.setattr(BrowserReadService, "_runner", runner)
    try:
        conversation = await new_conversation(client)
        initial = await settled(client, (await submit(client, conversation, goal))["run"]["id"])
        assert initial["run"]["status"] == "completed" and model_calls == (0 if direct_overview else 1), initial
        card = initial["clarification"]
        path = f"/api/browser/tasks/{card['browser_task_id']}"
        queued = (await client.get(path)).json()
        assert queued["mode"] == (mode if explicit else None)
        assert queued["operation"] == operation and queued["url"] == target
        if not explicit:
            assert queued["status"] == "choose_mode"
            selected = await client.post(f"{path}/mode", json={"mode": mode})
            assert selected.status_code == 200, selected.text
            queued = selected.json()
        answer = {
            "content": "已完成浏览器任务", "idempotency_key": "browser-continuation",
            "clarification_answer": {"question_id": card["id"], "text": "已完成浏览器任务"},
        }
        resume = f"/api/conversations/{conversation}/runs"
        assert (await client.post(resume, json=answer)).status_code == 409

        if mode == "local":
            assert queued["status"] == "waiting_device"
            code = (await client.post("/api/browser/pairing")).json()["code"]
            device = (await client.post("/api/browser/pairing/claim", json={"code": code, "name": "Chrome"})).json()
            headers = {"Authorization": f"Bearer {device['token']}"}
            assert (await client.get("/api/browser/devices")).json()[0]["name"] == "Chrome"
            tasks_url = "/api/browser/device/tasks"
            assert (await client.post(tasks_url, headers=headers, json={"url": display_url})).json() == []
            if overview:
                assert (await client.post(tasks_url, headers=headers, json={"url": target})).json() == []
            capability = {"overview_supported": True} if overview else {}
            received = (await client.post(tasks_url, headers=headers, json={"url": target, **capability})).json()
            assert [entry["id"] for entry in received] == [queued["id"]]
            result_url = f"{tasks_url}/{queued['id']}/result"
            claim_url = f"{tasks_url}/{queued['id']}/claim"
            if read:
                async with app.state.database.session_factory() as db:
                    slug = await db.scalar(select(Workspace.slug).where(Workspace.id == scope.workspace_id))
                assert slug
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as peer:
                    await add_identity(app, peer, workspace=slug)
                    assert (await peer.get(path)).status_code == 404
                    peer_code = (await peer.post("/api/browser/pairing")).json()["code"]
                    peer_device = (await peer.post("/api/browser/pairing/claim", json={
                        "code": peer_code, "name": "Edge",
                    })).json()
                    peer_headers = {"Authorization": f"Bearer {peer_device['token']}"}
                    assert (await peer.post(tasks_url, headers=peer_headers, json={"url": target})).json() == []
                    foreign = await peer.post(result_url, headers=peer_headers, json={
                        "url": target, "title": "订单", **result_data,
                    })
                    assert foreign.status_code == 404
                    assert (await peer.post(claim_url, headers=peer_headers)).status_code == 404
            if overview:
                old_extension = await client.post(claim_url, headers=headers, json={})
                assert old_extension.json()["error"]["code"] == "BROWSER_EXTENSION_UPGRADE_REQUIRED"
            claim = await client.post(claim_url, headers=headers, json=capability)
            if named_url:
                assert claim.status_code == 200 and claim.json() == received[0]
                assert (await client.post(claim_url, headers=headers, json={})).status_code == 409
                assert (await client.post(f"{path}/retry-local")).status_code == 409
                deferred = await client.post(f"{tasks_url}/{queued['id']}/defer", headers=headers,
                                             json={"reason": "navigation"})
                assert deferred.status_code == 200 and "登录" in deferred.json()["message"]
                assert (await client.post(f"{path}/retry-local")).status_code == 200
                assert (await client.post(claim_url, headers=headers, json=capability)).status_code == 200
            else:
                assert claim.status_code == 409
                assert claim.json()["error"]["code"] == "BROWSER_TASK_CONFIRM_PAGE"
                assert "先打开" in (await client.get(path)).json()["message"]
            wrong = await client.post(result_url, headers=headers, json={
                "url": display_url, "title": "订单", **result_data,
            })
            assert wrong.status_code == 409
            finished = await client.post(result_url, headers=headers, json={
                "url": target, "title": "订单", **result_data,
            })
        else:
            assert queued["status"] == "waiting_cloud" and queued["cloud_session_id"]
            assert "登录" in queued["message"]
            finished = await client.post(f"{path}/execute", json={})
            assert runner_actions == 2
        assert finished.status_code == 200, finished.text
        assert finished.json()["status"] == "completed"
        assert finished.json()["result"] == {"url": display_url, "title": "订单", **result_data}
        assert (await client.get(path)).json() == finished.json()
        resumed = await client.post(resume, json=answer)
        assert resumed.status_code == 202, resumed.text
        duplicate = await client.post(resume, json=answer)
        assert duplicate.json()["run"]["id"] == resumed.json()["run"]["id"]
        final = await settled(client, resumed.json()["run"]["id"])
        assert final["run"]["status"] == "completed" and model_calls == (1 if direct_overview else 2), final
        if needs_clarification:
            next_card = final["clarification"]
            assert next_card["question"] == followup and not next_card.get("browser_task_id")
            clarified = await client.post(resume, json={
                "content": "华东", "idempotency_key": "overview-followup",
                "clarification_answer": {"question_id": next_card["id"], "selected_options": ["华东"]},
            })
            assert clarified.status_code == 202, clarified.text
            after_answer = await settled(client, clarified.json()["run"]["id"])
            assert after_answer["run"]["status"] == "completed" and model_calls == 3, after_answer
        else:
            assert not final.get("clarification")
    finally:
        async with app.state.database.session_factory.begin() as db:
            await db.execute(delete(BrowserRecord).where(BrowserRecord.workspace_id == scope.workspace_id))
