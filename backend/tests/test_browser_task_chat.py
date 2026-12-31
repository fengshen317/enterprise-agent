"""在真实问答图和 PostgreSQL 中验证浏览器执行端选择及任务续接。"""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import delete, select

from app.agents.provider import DeepSeekProvider
from app.core.errors import ApplicationError
from app.main import create_app
from app.models.browser import BrowserRecord
from app.models.identity import User, Workspace
from app.schemas.browser_task import BrowserWorkflowState, BrowserWorkflowTable
from app.schemas.chat import ClarificationAnswer, RunCreate
from app.services.browser_read import BrowserReadService
from app.services.browser_tasks import (
    browser_task_mode,
    conversation_entry,
    direct_browser_overview_url,
    requested_browser_mode,
    user_named_browser_page,
)
from tests.auth_helpers import add_identity, copied_headers
from tests.test_chat_agent_integration import response
from tests.test_chat_integration import ControlledProvider, new_conversation, settled, submit
from tests.test_chat_integration import chat as chat


@pytest.mark.parametrize(("text", "mode"), [
    ("用本地浏览器读取", "local"), ("请通过远端浏览器执行", "cloud"),
    ("云端执行即可", "cloud"), ("你决定用本地还是远端", None), ("读取这个网页", None),
    ("别用本地，用远端浏览器读取", "cloud"),
])
def test_browser_execution_mode_from_user_text(text: str, mode: str | None) -> None:
    """区分明确指定的执行位置与浏览器任务自身的默认值。"""
    assert requested_browser_mode(text) == mode


@pytest.mark.parametrize(("messages", "expected"), [
    (["帮我查下这个月的工厂质量相关的问题 https://factory.test/"], "local"),
    (["读取这个网页"], "local"), (["你决定用本地还是远端"], "local"),
    (["云端浏览器打开 https://example.test"], "cloud"),
    (["已确认", "请用云端浏览器查询"], "cloud"),
    (["用本机浏览器", "请用远端读取"], "local"),
    (["不要用本机浏览器"], None), (["别使用本地，用云端浏览器查询"], "cloud"),
    (["不要用云端浏览器"], "local"), (["https://example.test/用云端浏览器"], "local"),
])
def test_browser_task_defaults(messages: list[str], expected: str | None) -> None:
    """本机默认值只在解析完原话后应用，不覆盖执行位置约束。"""
    assert browser_task_mode(messages) == expected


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
        assert queued["mode"] == (mode if explicit else "local")
        assert queued["operation"] == operation and queued["url"] == target
        if not explicit:
            assert queued["status"] == "waiting_device"
        if not explicit and mode == "cloud":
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
                                             json={"reason": "login_required"})
                assert deferred.status_code == 200 and deferred.json()["blocker"] == "login_required"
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


@pytest.fixture
async def workflow_chat(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider],
) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient, ControlledProvider]]:
    """清理浏览器任务记录后再让公共夹具清理用户与空间。"""
    app, _, _ = chat
    try:
        yield chat
    finally:
        workspace = app.state.test_scope.workspace_id
        async with app.state.database.session_factory.begin() as db:
            await db.execute(delete(BrowserRecord).where(BrowserRecord.workspace_id == workspace))


async def pair_browser_agent(app: FastAPI) -> None:
    """为当前测试用户开启本机浏览器和工具调度，外部请求由各用例单独约束。"""
    service = app.state.browser_read_service
    service.settings = service.settings.model_copy(update={
        "browserskill_enabled": True, "browser_pilot_enabled": True,
        "deepseek_api_key": SecretStr("test-only"),
        "browser_runner_url": "http://unused.test", "browser_runner_token": SecretStr("test-only"),
    })
    # 单网址直接交接依赖正常的工具装配，纯文本夹具不会进入浏览器路径。
    app.state.chat_runtime.settings = service.settings
    app.state.chat_runtime.provider = DeepSeekProvider(service.settings)
    scope = app.state.test_scope
    async with app.state.database.session_factory.begin() as db:
        user = await db.get_one(User, scope.user_id)
        db.add(BrowserRecord(
            user_id=scope.user_id, workspace_id=scope.workspace_id, kind="bsk_device",
            expires_at=datetime.now(UTC) + timedelta(minutes=10),
            payload={"name": "BrowserSkill · 测试", "session_version": user.session_version, "browser_id": "test"},
        ))


@pytest.mark.integration
async def test_browser_menu_memory_lifetime(
    workflow_chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider],
) -> None:
    """路径跨事务可见，重新学习替换旧值，过期或被撤销的设备不能再命中。"""
    from app.agents.browser_navigation import MENU_KIND, recall, remember, route_key

    app, _, _ = workflow_chat
    scope = app.state.test_scope
    factory = app.state.database.session_factory
    home = "https://example.test/"
    target = "事件明细"
    key = route_key(scope, home, "first", target)
    async with factory.begin() as db:
        assert await recall(db, scope, key, target) == []
        await remember(db, scope, key, ["旧入口", target])
    async with factory.begin() as db:
        assert await recall(db, scope, key, target) == ["旧入口", target]
        assert not await recall(db, scope, route_key(scope, home, "new", target), target)
        await remember(db, scope, key, ["监控", target])
    async with factory.begin() as db:
        row = (await db.scalars(select(BrowserRecord).where(
            BrowserRecord.kind == MENU_KIND, BrowserRecord.lookup == key,
        ))).one()
        assert row.payload == {"labels": ["监控", target]}
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    async with factory() as db:
        assert not await recall(db, scope, key, target)


@pytest.mark.integration
async def test_quality_history_is_conversation_and_device_scoped(
    workflow_chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider],
) -> None:
    """派生任务不续期原始授权，入口冲突、换设备或对话均不得静默调用。"""
    from uuid import uuid4

    app, client, _ = workflow_chat
    await pair_browser_agent(app)
    scope = app.state.test_scope
    factory = app.state.database.session_factory
    conv = UUID(await new_conversation(client))
    url = "https://factory.test/"
    async with factory.begin() as db:
        device = (await db.scalars(select(BrowserRecord.id).where(
            BrowserRecord.kind == "bsk_device", BrowserRecord.user_id == scope.user_id,
        ))).one()
        payload = {"url": url, "mode": "local", "conversation_id": str(conv), "operation": "overview",
                   "status": "completed", "automatic_target_confirmed": True, "bsk_device": str(device)}
        entry = BrowserRecord(user_id=scope.user_id, workspace_id=scope.workspace_id, kind="task",
                              expires_at=datetime.now(UTC) + timedelta(hours=1), payload=payload)
        db.add(entry)
        await db.flush()
        assert await conversation_entry(db, scope, conv, device) == (url, None)
        assert await conversation_entry(db, scope, uuid4(), device) == ("", None)
        assert await conversation_entry(db, scope, conv, uuid4()) == ("", None)
    async with factory.begin() as db:
        dates = ("2026-11-01", "2026-11-30")
        recent = BrowserRecord(user_id=scope.user_id, workspace_id=scope.workspace_id, kind="task",
                               expires_at=datetime.now(UTC) + timedelta(hours=1),
                               payload={**payload, "inherited_entry": True, "operation": "workflow",
                                        "quality_dates": list(dates), "agent_phase": "query"})
        db.add(recent)
        await db.flush()
        assert await conversation_entry(db, scope, conv, device) == (url, dates)
        recent.payload = {**payload, "url": "https://another.test/"}
        await db.flush()
        assert await conversation_entry(db, scope, conv, device) == ("", None)
        recent.payload = {**payload, "inherited_entry": True}
        original = await db.get_one(BrowserRecord, entry.id)
        original.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        await db.flush()
        assert await conversation_entry(db, scope, conv, device) == ("", None)


@pytest.mark.integration
async def test_single_message_browser_query(
    workflow_chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模型非法选择不派发，修正后在一个问答内完成查询、翻页和分析。"""
    from app.services.browserskill_page import controls

    app, client, _ = workflow_chat
    await pair_browser_agent(app)
    phases: list[str] = []

    async def observe(
        browser: BrowserReadService, identifier: UUID, binding: str, data: dict[str, Any],
    ) -> BrowserWorkflowState:
        """只对实际到达的步骤提供对应页面，提前读取数据会导致断言失败。"""
        assert binding == "test"
        phase = data["agent_phase"]
        phases.append(phase)
        data["page_signals"] = {"dates": {}}
        tables = []
        if phase != "observe":
            row = "1" if phase == "query" else "2"
            tables.append(BrowserWorkflowTable(columns=["编号"], rows=[[row]], truncated=False))
        return BrowserWorkflowState(
            url=data["url"], title="设备", tables=tables, available_headers=[["编号"]],
            controls=controls('@e1 button "查询"\n@e2 button "下一页"'),
        )

    monkeypatch.setattr("app.agents.browser_agent.perform", observe)
    model = Mock(ainvoke=AsyncMock(side_effect=[
        Mock(content='{"label":"@e5 删除"}', tool_calls=[]),
        Mock(content='{"label":"@e1 查询","column":"编号"}', tool_calls=[]),
        Mock(content='{"label":"@e2 下一页","column":"编号"}', tool_calls=[]),
        Mock(content="编号连续。", tool_calls=[]),
    ]))
    monkeypatch.setattr("app.agents.browser_query.create_llm", Mock(return_value=model))
    conversation = await new_conversation(client)
    run = await submit(client, conversation, "访问 https://example.test/devices ，查询前两页编号之和")
    snapshot = await settled(client, run["run"]["id"])
    assert snapshot["run"]["status"] == "completed" and not snapshot.get("clarification")
    assert phases == ["observe", "query", "page"]
    answer = snapshot["message"]["content"]
    assert "编号之和为 3" in answer and "编号连续" in answer
    work = (await client.get(f"/api/conversations/{conversation}/work")).json()
    assert len(work[0]["steps"]) == 4 and work[0]["steps"][-1]["title"] == "整理与交付"


@pytest.mark.integration
async def test_manual_workflow_returns_borrow_once(
    workflow_chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """问答续接只读取服务端保存的步骤，归还回执持久化后不会重复派发。"""
    from app.models.conversation import Run
    from app.services import browserskill_tasks as tasks

    app, client, _ = workflow_chat
    await pair_browser_agent(app)
    conversation = await new_conversation(client)
    run = await submit(client, conversation, "https://example.test/orders")
    run_id = UUID(run["run"]["id"])
    card = (await settled(client, str(run_id)))["clarification"]
    identifier = UUID(card["browser_task_id"])
    browser = app.state.browser_read_service
    async with browser.factory.begin() as db:
        row = await db.get_one(BrowserRecord, identifier)
        row.payload = {
            **row.payload, "operation": "workflow", "status": "completed", "workflow_id": str(identifier),
            "bsk_borrowed": 7, "bsk_session": "s", "tab_status": "borrowed",
        }
        saved = await db.get_one(Run, run_id)
        saved.clarification_context = {"browser_workflow_id": str(identifier)}

    async def release(settings: object, workflow: UUID, payload: dict[str, Any]) -> None:
        """只替代外部浏览器回执，授权范围和状态仍使用测试数据库。"""
        assert workflow == identifier and payload["bsk_borrowed"] == 7
        payload["tab_status"] = "returned"

    send = AsyncMock(side_effect=release)
    monkeypatch.setattr(tasks, "release_borrowed", send)
    await tasks.finish_workflow(browser, run_id)
    await tasks.finish_workflow(browser, run_id)
    send.assert_awaited_once()
    assert (await client.get(f"/api/browser/tasks/{identifier}")).json()["tab_status"] == "returned"


@pytest.mark.integration
async def test_skill_login_retry_claim(
    workflow_chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """复查期间刷新应看见执行中，动作已经派发但回执不明时不再提供登录重试。"""
    app, client, _ = workflow_chat
    await pair_browser_agent(app)
    conversation = await new_conversation(client)
    run = await submit(client, conversation, "https://example.test/orders")
    card = (await settled(client, run["run"]["id"]))["clarification"]
    identifier = card["browser_task_id"]
    path = f"/api/browser/tasks/{identifier}"
    await client.post(path + "/mode", json={"mode": "local"})
    endpoint = f"/api/browser/bsk/tasks/{identifier}"
    attempts = 0

    async def perform(browser: BrowserReadService, task_id: UUID, binding: str, data: dict[str, Any]) -> None:
        """模拟执行中刷新和重复点击，不接触外部设备。"""
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            data.update(bsk_session="s", bsk_tab=7)
            raise ApplicationError("BSK_LOGIN", "请登录", 409)
        assert attempts == 2 and data["bsk_session"] == "s" and data["bsk_tab"] == 7
        assert data["blocker"] == "login_required"
        refreshed = (await client.get(path)).json()
        assert refreshed["dispatched"] and refreshed["blocker"] is None
        assert (await client.post(endpoint)).json()["dispatched"]
        data["bsk_sent"] = True
        raise ApplicationError("BSK_LOGIN", "页面已跳转到登录页", 409)

    monkeypatch.setattr("app.services.browserskill_tasks.perform", perform)
    first = (await client.post(endpoint)).json()
    assert first["blocker"] == "login_required" and not first["dispatched"]
    second = (await client.post(endpoint + "?confirmed=true")).json()
    assert second["blocker"] == "page_unavailable" and second["dispatched"]
    assert (await client.post(endpoint)).json() == second and attempts == 2


@pytest.mark.integration
async def test_skill_routes_only_new_local_tasks(
    workflow_chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """选择本机后旧扩展不能抢任务；切换到云端必须移除设备和确认状态。"""
    app, client, _ = workflow_chat
    await pair_browser_agent(app)
    target = "https://example.test/orders"
    conversation = await new_conversation(client)
    run = await submit(client, conversation, target)
    card = (await settled(client, run["run"]["id"]))["clarification"]
    path = f"/api/browser/tasks/{card['browser_task_id']}"
    task = (await client.get(path)).json()
    assert task["status"] == "waiting_device" and task["mode"] == "local"
    assert task["browserskill"] and not task["confirm_action"]
    code = (await client.post("/api/browser/pairing")).json()["code"]
    device = (await client.post("/api/browser/pairing/claim", json={"code": code, "name": "Chrome"})).json()
    headers = {"Authorization": f"Bearer {device['token']}"}
    received = await client.post(
        "/api/browser/device/tasks", headers=headers, json={"url": target, "overview_supported": True},
    )
    assert received.json() == []

    async def offline(*args: object, **kwargs: object) -> None:
        """不访问外部执行器，只验证失败时的卡片仍属于云端。"""
        raise ApplicationError("BROWSER_UNAVAILABLE", "云端暂不可用", 503)

    monkeypatch.setattr(BrowserReadService, "open_task_cloud", offline)
    cloud = await client.post(path + "/mode", json={"mode": "cloud"})
    assert cloud.status_code == 200, cloud.text
    assert cloud.json()["mode"] == "cloud" and not cloud.json()["browserskill"]


@pytest.mark.integration
@pytest.mark.parametrize(("mode", "restart"), [
    pytest.param("cloud", False, id="cloud-retry"),
    pytest.param("local", False, id="local-retry"),
    pytest.param("cloud", True, id="cloud-restart"),
])
async def test_workflow_keeps_run_and_browser_selection(
    workflow_chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider], monkeypatch: pytest.MonkeyPatch, mode: str,
    restart: bool,
) -> None:
    """同一任务保留早会日报的登录、数据回执、补充信息和失败重试进度。"""
    from langchain_deepseek import ChatDeepSeek

    app, client, _ = workflow_chat
    runtime = app.state.chat_runtime
    target = "https://example.test/report"
    local = mode == "local"
    runtime.settings = runtime.settings.model_copy(update={
        "deepseek_api_key": SecretStr("test-only"),
        "browser_pilot_enabled": True, "browser_allowed_origin": "https://example.test",
        "browser_runner_url": "http://runner.test", "browser_runner_token": SecretStr("test-only"),
        "task_retry_attempts": 1,
    })
    runtime.provider = DeepSeekProvider(runtime.settings)
    app.state.browser_read_service.settings = runtime.settings
    model_calls = 0
    requests: list[tuple[str, object]] = []
    logged_in = False
    data_source = "https://example.test/report/devices"
    report_date = "2026-11-27"
    first_state = {
        "url": target, "title": "精益早会日报", "controls": [{"kind": "click", "label": "设备运转率"}],
        "tables": [{"columns": ["车间", "设备数"], "rows": [["总装车间", "14"]], "truncated": False}],
    }
    next_state = {
        "url": data_source, "title": "设备运转率",
        "controls": [{"kind": "filter", "label": "报表日期", "value": report_date}],
        "tables": [{"columns": ["设备", "实际值"], "rows": [["一号设备", "72%"]], "truncated": False}],
    }
    question = "早会汇报需要采用哪个班次？"
    answer = "白班"
    recovering_model = asyncio.Event()

    async def model_reply(request: httpx.Request) -> httpx.Response:
        """模拟模型根据真实回传的控件选择查询，并核对上一阶段来源。"""
        nonlocal model_calls
        model_calls += 1
        body = json.loads(request.content)
        tool_keys = {tool["function"]["name"] for tool in body["tools"]}
        if model_calls == 1:
            first = {"operation": "workflow"} if local else {"operation": "workflow", "url": target}
            return response(name="run_browser_task", arguments=first)
        latest = body["messages"][-1]["content"]
        if model_calls == 2:
            assert "run_browser_task" in tool_keys and "设备运转率" in latest and "浏览器任务起始地址" in latest
            return response(name="run_browser_task", arguments={
                "operation": "workflow", "url": target, "action": {"kind": "click", "label": "设备运转率"},
            })
        assert "一号设备" in latest and "72%" in latest and "已经查询的步骤" in latest
        if model_calls == 3:
            assert "ask_user" in tool_keys
            return response(name="ask_user", arguments={"question": question, "mode": "text"})
        assert answer in latest
        if model_calls == 4:
            if restart:
                # 保持整理步骤运行中，使第二次停机能够打断真实的自动续跑。
                recovering_model.set()
                await asyncio.Event().wait()
            return httpx.Response(503, json={"error": {"message": "受控模型首次汇总失败"}})
        assert model_calls == 5
        return response(f"{answer}一号设备的运转率为 72%。")

    def model(**kwargs: Any) -> ChatDeepSeek:
        """使用受控模型端点运行实际问答编排。"""
        return ChatDeepSeek(**kwargs, http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(model_reply)))

    async def runner(
        service: BrowserReadService, method: str, path: str, *, body: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """验证 API 在等待时探测登录，在用户成功后驱动同一个运行器会话。"""
        assert not local and method == "POST"
        requests.append((path, body))
        if path == "/sessions":
            return httpx.Response(200, json={"title": "日报"})
        if not logged_in:
            raise ApplicationError("BROWSER_LOGIN_REQUIRED", "需要登录日报", 409)
        if path.endswith("/ready"):
            return httpx.Response(200, json={"ready": True})
        assert path.endswith("/workflow") and body is not None
        result = next_state if body.get("action") else first_state
        return httpx.Response(200, json={**result, "document_url": result["url"]})

    monkeypatch.setattr("langchain_deepseek.ChatDeepSeek", model)
    monkeypatch.setattr(BrowserReadService, "_runner", runner)
    conversation = await new_conversation(client)
    goal = (
        f"查当前网页中 {report_date} 的精益早会日报" if local
        else f"用云端浏览器查 {report_date} 的精益早会日报设备详情 {target}"
    )
    first_result = await settled(client, (await submit(client, conversation, goal))["run"]["id"])
    task_id = first_result["run"]["id"]
    progress_url = f"/api/conversations/{conversation}/work"
    pending_url = "/api/chat-work/pending"

    async def progress(run_id: str, status: str, work_client: httpx.AsyncClient = client) -> dict[str, Any]:
        """查询当前轮的任务进度，并核对待办与对话状态一致。

        Args:
            run_id: 本轮运行标识。
            status: 预期任务状态。
            work_client: 当前运行中的应用客户端。

        Returns:
            对话中的任务进度。
        """
        result = await work_client.get(progress_url)
        assert result.status_code == 200, result.text
        task, = result.json()
        identity_keys = ("id", "conversation_id", "run_id", "status")
        identity = task_id, conversation, run_id, status
        assert tuple(task[key] for key in identity_keys) == identity
        pending = await work_client.get(pending_url)
        assert pending.status_code == 200, pending.text
        pending_identities = [tuple(item[key] for key in identity_keys) for item in pending.json()]
        assert pending_identities == ([] if status in {"running", "completed"} else [identity])
        return task

    def receipt(steps: list[dict[str, Any]], source: str, *values: str) -> dict[str, Any]:
        """从来源和实际读取的业务值定位已完成的浏览器步骤。

        Args:
            steps: 当前任务的步骤。
            source: 浏览器实际访问的页面地址。
            *values: 回执中需要保留的业务值。

        Returns:
            匹配的浏览器步骤。
        """
        matches = [
            step for step in steps
            if step["source_url"] == source
            and all(any(value in str(fact["value"]) for fact in step["facts"]) for value in values)
        ]
        assert len(matches) == 1, steps
        step = matches[0]
        assert step["status"] == "completed" and step["finished_at"]
        return step

    card = first_result["clarification"]
    path = f"/api/browser/tasks/{card['browser_task_id']}"
    if local:
        pairing = (await client.post("/api/browser/pairing")).json()["code"]
        device = (await client.post("/api/browser/pairing/claim", json={"code": pairing, "name": "Edge"})).json()
        headers = {"Authorization": f"Bearer {device['token']}"}
        assert (await client.get(path)).json()["url"] == ""
        current_tasks = (await client.post("/api/browser/device/tasks", headers=headers, json={
            "workflow_supported": True, "url": target,
        })).json()
        assert [task["id"] for task in current_tasks] == [card["browser_task_id"]]
        device_path = f"/api/browser/device/tasks/{card['browser_task_id']}"
        claim = await client.post(device_path + "/claim", headers=headers, json={
            "workflow_supported": True, "bind_url": target,
        })
        assert claim.status_code == 200 and claim.json()["workflow_step"] == 1
        first = claim.json()
        paused = await client.post(device_path + "/defer", headers=headers, json={"reason": "login_required"})
        assert paused.json()["blocker"] == "login_required"
        assert (await progress(task_id, "waiting_login"))["reason"]
        reclaims = await asyncio.gather(*(client.post(device_path + "/claim", headers=headers, json={
            "workflow_supported": True, "resume_login": True,
        }) for _ in range(2)))
        assert sorted(result.status_code for result in reclaims) == [200, 409]
        assert (await client.post(device_path + "/result", headers=headers, json=first_state)).status_code == 200
    else:
        waiting = (await client.get(path)).json()
        assert waiting["blocker"] == "login_required"
        assert (await client.post(f"{path}/execute?automatic=true")).json()["blocker"] == "login_required"
        assert (await progress(task_id, "waiting_login"))["reason"]
        logged_in = True
        replies = await asyncio.gather(
            client.post(f"{path}/execute?automatic=true"), client.post(f"{path}/execute"),
        )
        assert all(reply.json().get("status") == "completed" for reply in replies)
        assert len([request for request, _ in requests if request.endswith("/workflow")]) == 2

    async def continue_task(card: dict[str, Any], index: int, content: str = "已完成浏览器任务") -> dict[str, Any]:
        """提交同一问答中的浏览器结果或补充信息。"""
        accepted = await client.post(f"/api/conversations/{conversation}/runs", json={
            "content": content, "idempotency_key": f"workflow-{index}",
            "clarification_answer": {"question_id": card["id"], "text": content},
        })
        assert accepted.status_code == 202, accepted.text
        return await settled(client, accepted.json()["run"]["id"])

    second_run = await continue_task(card, 1)
    second = second_run["clarification"]
    if local:
        next_path = f"/api/browser/device/tasks/{second['browser_task_id']}"
        claim = await client.post(next_path + "/claim", headers=headers, json={"workflow_supported": True})
        assert claim.status_code == 200, claim.text
        assert claim.json()["workflow_id"] == first["workflow_id"] and claim.json()["workflow_step"] == 2
        assert claim.json()["action"]["label"] == "设备运转率"
        assert (await client.post(next_path + "/result", headers=headers, json=next_state)).status_code == 200
    else:
        second_task = (await client.get(f"/api/browser/tasks/{second['browser_task_id']}")).json()
        assert second_task["cloud_session_id"] == waiting["cloud_session_id"]
        assert second_task["status"] == "completed"
        assert [uri for uri, _ in requests].count("/sessions") == 1
    asked = await continue_task(second, 2)
    assert asked["run"]["status"] == "completed" and asked["clarification"]["question"] == question
    waiting_input = await progress(asked["run"]["id"], "waiting_input")
    assert waiting_input["reason"]
    opened_receipt = receipt(waiting_input["steps"], target, "总装车间", "14")
    device_receipt = receipt(waiting_input["steps"], data_source, "一号设备", "72%")
    assert any("日期" in fact["label"] and fact["value"] == report_date for fact in device_receipt["facts"])
    assert opened_receipt["id"] != device_receipt["id"]
    browser_requests = requests[:]

    retry_url = f"/api/chat-work/{task_id}/retry"

    @asynccontextmanager
    async def restarted_client() -> AsyncIterator[httpx.AsyncClient]:
        """使用同一测试账号和独立 PostgreSQL 启动全新的应用实例。

        Yields:
            已沿用原测试登录状态的客户端。
        """
        replacement = create_app(runtime.settings, runtime.provider)
        async with replacement.router.lifespan_context(replacement):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=replacement), base_url="http://fresh", headers=copied_headers(client),
            ) as fresh:
                yield fresh

    async with AsyncExitStack() as sessions:
        work_client = client
        if restart:
            # 复现请求已提交但后台尚未领取时的进程中断。
            orphan = await runtime.create_run(UUID(conversation), RunCreate(
                content=answer, idempotency_key="workflow-restart",
                clarification_answer=ClarificationAnswer(
                    question_id=UUID(asked["clarification"]["id"]), text=answer,
                ),
            ), app.state.test_scope)
            assert orphan.run.status == "pending"
            orphan_id = str(orphan.run.id)
            await runtime.close()
            async with restarted_client() as restored:
                first_restart = await settled(restored, orphan_id)
                assert first_restart["run"]["error_code"] == "PROCESS_RESTARTED"
                await asyncio.wait_for(recovering_model.wait(), 10)
                task, = (await restored.get(progress_url)).json()
                auto_run_id = task["run_id"]
                assert auto_run_id != orphan_id
                await progress(auto_run_id, "running", restored)
                duplicate = await restored.post(retry_url, json={"run_id": orphan_id})
                assert duplicate.status_code == 202 and duplicate.json()["run"]["id"] == auto_run_id

            work_client = await sessions.enter_async_context(restarted_client())
            failed = await settled(work_client, auto_run_id)
            expected_error = "PROCESS_RESTARTED"
            assert model_calls == 4
        else:
            failed = await continue_task(asked["clarification"], 3, answer)
            expected_error = "HTTP_503"

        failed_id = failed["run"]["id"]
        assert failed["run"]["status"] == "failed" and failed["run"]["error_code"] == expected_error, failed
        failed_progress = await progress(failed_id, "retryable", work_client)
        assert failed_progress["reason"]
        assert receipt(failed_progress["steps"], data_source, "一号设备", "72%") == device_receipt

        retry_body = {"run_id": failed_id}
        if not local and not restart:
            async with app.state.database.session_factory() as db:
                slug = await db.scalar(select(Workspace.slug).where(Workspace.id == app.state.test_scope.workspace_id))
            assert slug
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as peer:
                await add_identity(app, peer, workspace=slug)
                pending = await peer.get(pending_url)
                assert pending.status_code == 200 and pending.json() == []
                assert (await peer.get(progress_url)).status_code == 404
                assert (await peer.post(retry_url, json=retry_body)).status_code == 404

        left, right = await asyncio.gather(
            work_client.post(retry_url, json=retry_body), work_client.post(retry_url, json=retry_body),
        )
        assert left.status_code == right.status_code == 202, (left.text, right.text)
        retry_id = left.json()["run"]["id"]
        assert retry_id != failed_id and right.json()["run"]["id"] == retry_id
        final = await settled(work_client, retry_id)
        assert final["run"]["status"] == "completed" and not final.get("clarification") and model_calls == 5, final
        assert f"{answer}一号设备的运转率为 72%" in final["message"]["content"]
        repeated = await work_client.post(retry_url, json=retry_body)
        assert repeated.status_code == 202 and repeated.json()["run"]["id"] == retry_id
        completed = await progress(retry_id, "completed", work_client)
        assert receipt(completed["steps"], target, "总装车间", "14") == opened_receipt
        assert receipt(completed["steps"], data_source, "一号设备", "72%") == device_receipt
    assert requests == browser_requests
    if local:
        pending_device = await client.post("/api/browser/device/tasks", headers=headers, json={
            "url": target, "workflow_supported": True,
        })
        assert pending_device.status_code == 200 and pending_device.json() == []
