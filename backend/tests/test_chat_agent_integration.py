"""真实数据库与真实 Deep Agents 图验证对话内规划、并行委派及重试。"""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr

from app.agents.provider import DeepSeekProvider
from app.schemas.chat import RunCreate
from app.schemas.chat_agent import DelegateArgs, PlanArgs, ProgressArgs
from app.services.chat_agent import ChatAgentExecutor
from tests.test_approvals_integration import wait_approval
from tests.test_chat_integration import ControlledProvider, new_conversation, settled, submit
from tests.test_chat_integration import chat as chat
from tests.test_tools_integration import executor_for

pytestmark = pytest.mark.integration

# 覆盖率跟踪和首次 SDK 加载在 Windows 上较慢，行为验证不以冷启动耗时作为失败条件。
STREAM_TEST_TIMEOUT_SECONDS = 30


async def test_question_card_roundtrip_through_sdk_and_history(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider], monkeypatch: pytest.MonkeyPatch
) -> None:
    """真实 PostgreSQL 及 SDK 图贯通模型追问、刷新、组合答复与后续交付。

    Args:
        chat: 使用独立数据库和已登录用户的 HTTP 应用。
        monkeypatch: 替换模型 HTTP 传输以验证发出的工具和消息。
    """
    from langchain_deepseek import ChatDeepSeek

    app, client, _ = chat
    runtime = app.state.chat_runtime
    runtime.settings = runtime.settings.model_copy(update={"deepseek_api_key": SecretStr("test-only")})
    runtime.provider = DeepSeekProvider(runtime.settings)
    goal = "帮我改写这份内部会议通知。"
    question = "通知的收件人有哪些？"
    selected = ["总部", "分公司"]
    note = "限销售部"
    calls = 0

    async def transport(request: httpx.Request) -> httpx.Response:
        """第一轮主动询问，第二轮仅在请求真正包含原任务和用户答复时成功。"""
        nonlocal calls
        calls += 1
        body = json.loads(request.content)
        if calls == 1:
            assert "ask_user" in {item["function"]["name"] for item in body["tools"]}
            return response(name="ask_user", arguments={
                "question": question, "mode": "multiple", "options": [*selected, "外部客户"],
                "reason": "受众决定通知称呼。",
            })
        latest = body["messages"][-1]["content"]
        assert calls == 2 and goal in latest and question in latest
        assert all(answer in latest for answer in [*selected, note])
        return response("请总部及各分公司销售部同事参加会议。")

    def model(**kwargs: Any) -> ChatDeepSeek:
        """保留模型适配器和工具执行图，注入可复现的供应商响应。"""
        return ChatDeepSeek(**kwargs, http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(transport)))

    monkeypatch.setattr("langchain_deepseek.ChatDeepSeek", model)
    conversation = await new_conversation(client)
    initial = await submit(client, conversation, goal)
    initial_id = initial["run"]["id"]
    waiting = await settled(client, initial_id)
    assert waiting["run"]["status"] == "completed" and calls == 1
    card = waiting["clarification"]
    assert card["mode"] == "multiple" and card["status"] == "pending" and card["question"] == question
    history_url = f"/api/conversations/{conversation}/messages"
    assert (await client.get(history_url)).json()["items"][-1]["clarification"] == card
    audit = (await client.get(f"/api/runs/{initial_id}/tool-calls")).json()
    assert [row["tool_name"] for row in audit].count("ask_user") == 1
    body = {"content": note, "idempotency_key": "answer", "clarification_answer": {
        "question_id": card["id"], "selected_options": selected, "text": note,
    }}
    resumed = await client.post(f"/api/conversations/{conversation}/runs", json=body)
    assert resumed.status_code == 202, resumed.text
    final = await settled(client, resumed.json()["run"]["id"])
    assert final["run"]["status"] == "completed"
    assert final["message"]["content"] == "请总部及各分公司销售部同事参加会议。"
    assert final["clarification"] is None and calls == 2
    answered = (await client.get(history_url)).json()["items"][1]["clarification"]
    assert answered["status"] == "answered"
    assert answered["selected_options"] == selected and answered["answer_text"] == note


def response(
    content: str = "", name: str | None = None, arguments: dict[str, Any] | None = None,
    *, tool_calls: list[tuple[str, dict[str, Any] | None]] | None = None,
) -> httpx.Response:
    """构造供应商 SSE，不伪造 Agent 图。

    Args:
        content: 模型正文。
        name: 工具名称。
        arguments: 工具参数。
        tool_calls: 可用于模拟模型同批提出多个工具动作。

    Returns:
        SDK 可读取的传输响应。
    """
    delta: dict[str, Any] = {"content": content}
    calls = tool_calls if tool_calls is not None else [(name, arguments)] if name else []
    if calls:
        delta = {
            "tool_calls": [
                {
                    "index": index,
                    "id": f"call-{index}-{tool}",
                    "type": "function",
                    "function": {"name": tool, "arguments": json.dumps(params, ensure_ascii=False)},
                }
                for index, (tool, params) in enumerate(calls)
            ]
        }
    payload = {
        "id": "chat-agent",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "deepseek-flash",
        "choices": [{"index": 0, "delta": delta, "finish_reason": "tool_calls" if calls else "stop"}],
    }
    return httpx.Response(
        200, text="data: " + json.dumps(payload) + "\n\ndata: [DONE]\n\n", headers={"Content-Type": "text/event-stream"}
    )


async def test_sdk_requests_one_approval_when_model_batches_writes(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同一轮只有一张审批卡，模型先拿到首个动作的决策结果。"""
    from langchain_deepseek import ChatDeepSeek

    app, client, _ = chat
    runtime = app.state.chat_runtime
    runtime.settings = runtime.settings.model_copy(update={"deepseek_api_key": SecretStr("test-only")})
    runtime.provider = DeepSeekProvider(runtime.settings)
    planned = asyncio.Event()
    requests = 0

    async def transport(request: httpx.Request) -> httpx.Response:
        """先提出两个写工具，后续只能看到首个动作的审批结果。"""
        nonlocal requests
        requests += 1
        body = json.loads(request.content)
        if requests == 1:
            planned.set()
            return response(tool_calls=[
                ("create_private_skill", {
                    "name": "待审批的技能", "key": "first-draft", "description": "说明", "content_md": "正文",
                }),
                ("create_private_skill", {
                    "name": "后续技能", "key": "second-draft", "description": "说明", "content_md": "正文",
                }),
            ])
        tools = [item for item in body["messages"] if item["role"] == "tool"]
        assert len(tools) == 1 and "APPROVAL_REJECTED" in tools[0]["content"]
        return response("操作已拒绝。")

    def model(**kwargs: Any) -> ChatDeepSeek:
        """以受控模型 HTTP 响应驱动真实 SDK 和审批。"""
        return ChatDeepSeek(**kwargs, http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(transport)))

    monkeypatch.setattr("langchain_deepseek.ChatDeepSeek", model)
    initial = await submit(client, await new_conversation(client), "建立两个测试技能草稿")
    run_id = UUID(initial["run"]["id"])
    await asyncio.wait_for(planned.wait(), 10)
    approval = await wait_approval(client, run_id)
    assert approval["args_preview"]["name"] == "待审批的技能"
    decided = await client.post(f"/api/runs/{run_id}/approvals/{approval['id']}/decide", json={"decision": "reject"})
    assert decided.is_success
    final = await settled(client, str(run_id))
    assert final["run"]["status"] == "completed" and final["message"]["content"] == "操作已拒绝。"
    records = (await client.get(f"/api/runs/{run_id}/approvals")).json()
    assert len(records) == 1 and records[0]["status"] == "rejected"


async def test_live_answer_is_visible_before_completion_and_replaced_on_retry(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider], monkeypatch: pytest.MonkeyPatch
) -> None:
    """真实 SDK 在失败前发布临时正文，重试和终态不会拼入旧尝试。"""
    from langchain_deepseek import ChatDeepSeek

    app, client, _ = chat
    runtime = app.state.chat_runtime
    runtime.settings = runtime.settings.model_copy(update={
        "deepseek_api_key": SecretStr("test-only"),
        "task_retry_base_seconds": 0.001,
        "task_retry_max_seconds": 0.001,
    })
    runtime.provider = DeepSeekProvider(runtime.settings)
    fail_first = asyncio.Event()
    retry_started = asyncio.Event()
    release_retry = asyncio.Event()
    finish_retry = asyncio.Event()
    attempts = 0

    class PartialResponse(httpx.AsyncByteStream):
        """模拟收到第一段后断线或继续等待后续片段。"""

        def __init__(self, failing: bool) -> None:
            """绑定本次模拟响应的终止方式。"""
            self.failing = failing

        async def __aiter__(self) -> AsyncIterator[bytes]:
            """先发正文片段，再根据测试信号报告失败或结束。"""
            text = "旧尝试片段" if self.failing else "新回答"
            first = response(text).content.split(b"data: [DONE]", 1)[0]
            yield first.replace(b'"finish_reason": "stop"', b'"finish_reason": null')
            if self.failing:
                await fail_first.wait()
                raise httpx.ReadError("fixture stream interrupted")
            await finish_retry.wait()
            yield response("已完成").content

    async def transport(request: httpx.Request) -> httpx.Response:
        """为两次模型调用提供独立的流连接。"""
        nonlocal attempts
        assert json.loads(request.content)["stream"] is True
        attempts += 1
        if attempts > 1:
            retry_started.set()
            await release_retry.wait()
        return httpx.Response(
            200, stream=PartialResponse(attempts == 1), headers={"Content-Type": "text/event-stream"}
        )

    def model(**kwargs: Any) -> ChatDeepSeek:
        """以模拟 HTTP 注入实际 SDK。"""
        return ChatDeepSeek(**kwargs, http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(transport)))

    monkeypatch.setattr("langchain_deepseek.ChatDeepSeek", model)
    conversation = await new_conversation(client)
    created = await submit(client, conversation)
    run_id = created["run"]["id"]

    async def wait_for_preview(expected: str) -> None:
        """检查运行未终止时的可恢复快照。"""
        async with asyncio.timeout(STREAM_TEST_TIMEOUT_SECONDS):
            while True:
                result = await client.get(f"/api/runs/{run_id}")
                snapshot = result.json()
                assert result.status_code == 200 and snapshot["run"]["status"] in {"pending", "running"}, snapshot
                if snapshot["run"]["status"] == "running" and snapshot["message"]["content"] == expected:
                    return
                await asyncio.sleep(0.05)

    await wait_for_preview("旧尝试片段")
    assert (await runtime.store.snapshot(UUID(run_id))).message.content == ""
    fail_first.set()
    await asyncio.wait_for(retry_started.wait(), STREAM_TEST_TIMEOUT_SECONDS)
    await wait_for_preview("")
    release_retry.set()
    await wait_for_preview("新回答")
    finish_retry.set()
    terminal = await settled(client, run_id)
    assert terminal["run"]["status"] == "completed" and terminal["message"]["content"] == "新回答已完成"
    assert (await runtime.store.snapshot(UUID(run_id))).message.content == "新回答已完成"
    assert attempts == 2


async def test_chat_plan_parallel_agents_retry_and_private_history(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider], monkeypatch: pytest.MonkeyPatch
) -> None:
    """同一问答内规划并行委派；模型重试不重放子任务，刷新保留真实审计。

    Args:
        chat: 真实数据库应用。
        monkeypatch: 仅替换 HTTP 传输。
    """
    from langchain_deepseek import ChatDeepSeek

    app, client, _ = chat
    runtime = app.state.chat_runtime
    runtime.settings = runtime.settings.model_copy(
        update={
            "deepseek_api_key": SecretStr("test-only"),
            "task_retry_base_seconds": 0.001,
            "task_retry_max_seconds": 0.001,
        }
    )
    runtime.provider = DeepSeekProvider(runtime.settings)
    child_started = 0
    main_requests = 0
    together = asyncio.Event()
    plan = {"steps": [{"title": "独立分析与复核", "status": "in_progress"}]}

    async def transport(request: httpx.Request) -> httpx.Response:
        """通过真实图的请求区分主 Agent 和独立子 Agent。

        Args:
            request: 模型真实 HTTP 请求。

        Returns:
            可控 SSE 或一次瞬时限流。
        """
        nonlocal child_started, main_requests
        body = json.loads(request.content)
        names = {item["function"]["name"] for item in body.get("tools", [])}
        system = str(body["messages"][0]["content"])
        if "独立的" in system:
            assert names == {
                "get_my_run_stats", "search_uploaded_materials", "read_uploaded_material",
                "read_web_page", "github_list_files", "github_read_file",
            }
            tool_messages = [message for message in body["messages"] if message["role"] == "tool"]
            if not tool_messages:
                assert len(body["messages"]) == 2
                child_started += 1
                if child_started == 2:
                    together.set()
                await asyncio.wait_for(together.wait(), 3)
                return response(name="get_my_run_stats", arguments={"days": 7})
            result = json.loads(tool_messages[-1]["content"])
            assert result["ok"] and result["data"]["total"] == 1
            return response("子任务真实图结果")
        expected_tools = {
            "ask_user",
            "run_browser_task",
            "read_browser_result",
            "get_my_run_stats",
            "read_web_page",
            "github_list_files",
            "github_read_file",
            "search_uploaded_materials",
            "read_uploaded_material",
            "update_plan",
            "delegate_tasks",
            "create_private_skill",
            "create_deliverable",
            "publish_private_skill",
            "create_private_agent",
        }
        if child_started:
            expected_tools.add("report_progress")
        assert names == expected_tools
        main_requests += 1
        if main_requests == 1:
            return response(name="update_plan", arguments=plan)
        if main_requests == 2:
            return response(
                name="delegate_tasks",
                arguments={
                    "tasks": [
                        {"role": "analyst", "title": "分析方案", "instruction": "分析用户给出的目标A"},
                        {"role": "reviewer", "title": "独立复核", "instruction": "复核用户给出的目标A"},
                    ]
                },
            )
        if main_requests == 3:
            return httpx.Response(429, json={"error": {"code": "rate_limit"}}, headers={"Retry-After": "0"})
        if main_requests == 4:
            plan["steps"][0]["status"] = "completed"
            return response(name="update_plan", arguments=plan)
        return response("已根据两个子 Agent 的结果汇总。")

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)):

        def model(**kwargs: Any) -> ChatDeepSeek:
            """给真实供应商适配器注入传输。

            Args:
                kwargs: 模型配置。

            Returns:
                真实模型适配器。
            """
            return ChatDeepSeek(**kwargs, http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(transport)))

        monkeypatch.setattr("langchain_deepseek.ChatDeepSeek", model)
        conversation = await new_conversation(client)
        snapshot = await submit(client, conversation, "制定计划并让分析员与复核员独立分析")
        terminal = await settled(client, snapshot["run"]["id"])
    assert terminal["run"]["status"] == "completed", json.dumps(terminal, ensure_ascii=False)
    assert terminal["message"]["content"] == "已根据两个子 Agent 的结果汇总。"
    assert child_started == 2 and main_requests == 5
    path = f"/api/runs/{snapshot['run']['id']}/tool-calls"
    audits = (await client.get(path)).json()
    children = [row for row in audits if row["tool_name"] == "delegate_agent"]
    assert len(children) == 2 and all(row["status"] == "completed" for row in children)
    plans = [row for row in audits if row["tool_name"] == "update_plan"]
    assert len(plans) == 2 and json.loads(plans[-1]["result"])["steps"][0]["status"] == "completed"
    assert (await client.get(path)).json() == audits
    assert "子任务真实图结果" in json.dumps(audits, ensure_ascii=False)
    follow = await app.state.chat_runtime.store.create_run(
        UUID(conversation), RunCreate(content="补充复核", idempotency_key="follow"), "test", app.state.test_scope
    )
    background = await app.state.chat_runtime.store.agent_context(follow.run.id)
    assert "子任务真实图结果" in background and "制定计划" in background


async def test_cancel_delegation_settles_all_children(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider], monkeypatch: pytest.MonkeyPatch
) -> None:
    """取消委派必须清理两条正在运行的子 Agent。

    Args:
        chat: 已登录数据库应用。
        monkeypatch: 替换子 Agent 模型边界。
    """
    app, client, _ = chat
    base = await executor_for(app, client)
    executor = ChatAgentExecutor(base.factory, base.settings, base.run_id)
    started = 0
    both = asyncio.Event()

    async def blocked(self: DeepSeekProvider, history: list[tuple[str, str]]) -> AsyncIterator[str]:
        """保持子图运行以验证取消传播。

        Args:
            self: 独立适配器。
            history: 子任务上下文。

        Yields:
            不会发送的正文。
        """
        nonlocal started
        started += 1
        if started == 2:
            both.set()
        await asyncio.Event().wait()
        yield "不会返回"

    monkeypatch.setattr(DeepSeekProvider, "stream", blocked)
    task = asyncio.create_task(
        executor.invoke(
            "delegate_tasks",
            {
                "tasks": [
                    {"role": "analyst", "title": "A", "instruction": "A"},
                    {"role": "reviewer", "title": "B", "instruction": "B"},
                ]
            },
        )
    )
    await asyncio.wait_for(both.wait(), 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    audits = (await client.get(f"/api/runs/{base.run_id}/tool-calls")).json()
    assert len(audits) == 3 and all(row["status"] == "cancelled" for row in audits)


@pytest.mark.parametrize(
    "schema,body",
    [
        (PlanArgs, {"steps": []}),
        (PlanArgs, {"steps": [{"title": "步骤", "status": "unknown"}]}),
        (DelegateArgs, {"tasks": [{"role": "admin", "title": "越权", "instruction": "执行"}]}),
        (DelegateArgs, {"tasks": [], "user_id": "spoof"}),
        (ProgressArgs, {"message": "没有对应业务结果"}),
        (ProgressArgs, {"source_call_id": str(uuid4()), "message": "   "}),
        (ProgressArgs, {"source_call_id": str(uuid4()), "message": "首行\n续行"}),
        (ProgressArgs, {"source_call_id": str(uuid4()), "message": "长" * 181}),
    ],
)
def test_agent_inputs_are_bounded(schema: Any, body: dict[str, Any]) -> None:
    """身份、角色和计划状态不能由模型任意扩展。

    Args:
        schema: 输入模型。
        body: 不合法输入。
    """
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        schema.model_validate(body)


@pytest.mark.parametrize(
    "kind,expected,attempts",
    [
        ("network", "NETWORK_UNAVAILABLE", 3),
        ("auth", "MODEL_AUTH_DENIED", 1),
        ("long_wait", "RETRY_WAIT_TOO_LONG", 1),
    ],
)
async def test_model_retry_bounds_and_safe_journal(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider], kind: str, expected: str, attempts: int
) -> None:
    """瞬断有限重试，鉴权与长等待不盲重试，也不保存供应商私密正文。

    Args:
        chat: 测试数据库应用。
        kind: 注入异常类别。
        expected: 安全错误码。
        attempts: 预期实际调用次数。
    """
    from app.core.errors import ApplicationError

    app, client, _ = chat
    base = await executor_for(app, client)
    settings = base.settings.model_copy(update={"task_retry_base_seconds": 0.001, "task_retry_max_seconds": 0.001})
    executor = ChatAgentExecutor(base.factory, settings, base.run_id)
    requests = 0

    async def broken() -> str:
        """注入异常并记录真实请求次数。

        Returns:
            不会返回的正文。
        """
        nonlocal requests
        requests += 1
        request = httpx.Request("POST", "https://example.invalid")
        if kind == "network":
            raise httpx.ConnectError("private-key-provider-body", request=request)
        response = httpx.Response(
            401 if kind == "auth" else 429,
            request=request,
            json={"error": "private-key-provider-body"},
            headers={"Retry-After": "999"},
        )
        raise httpx.HTTPStatusError("private-key-provider-body", request=request, response=response)

    with pytest.raises(ApplicationError) as found:
        await executor.model_call(broken)
    assert found.value.code == expected
    assert requests == attempts
    audits = (await client.get(f"/api/runs/{base.run_id}/tool-calls")).json()
    assert len(audits) == 1 and audits[0]["status"] == "failed"
    assert audits[0]["error_code"] == expected
    assert "private-key" not in json.dumps(audits)


async def test_plan_validation_and_delegation_quota(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider], monkeypatch: pytest.MonkeyPatch
) -> None:
    """无效计划留下失败审计，超额子任务不会触发额外模型调用。

    Args:
        chat: 已登录数据库应用。
        monkeypatch: 替换子模型输出边界。
    """
    app, client, _ = chat
    base = await executor_for(app, client)
    executor = ChatAgentExecutor(base.factory, base.settings, base.run_id)
    invalid = json.loads(await executor.invoke("update_plan", {"steps": [], "user_id": "spoof"}))
    assert invalid["error_code"] == "TOOL_INVALID_ARGUMENTS"
    calls = 0

    async def generated(self: DeepSeekProvider, history: list[tuple[str, str]]):
        """只统计实际进入子模型的次数。

        Args:
            self: 模型适配器。
            history: 独立上下文。

        Yields:
            最小测试结果。
        """
        nonlocal calls
        calls += 1
        yield "已分析"

    monkeypatch.setattr(DeepSeekProvider, "stream", generated)
    task = {"role": "analyst", "title": "分析", "instruction": "独立分析"}
    for _ in range(4):
        await executor.invoke("delegate_tasks", {"tasks": [task, task]})
    assert calls == 6
    audits = (await client.get(f"/api/runs/{base.run_id}/tool-calls")).json()
    assert any(row["error_code"] == "DELEGATION_LIMIT" for row in audits)
    assert "spoof" not in json.dumps(audits)


async def test_public_progress_bound_to_completed_action(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider],
) -> None:
    """并发汇报同一依据只成功一次，摘要留在运行审计中，不消耗业务工具额度。

    Args:
        chat: 已登录的独立测试数据库应用。
    """
    app, client, _ = chat
    base = await executor_for(app, client)
    executor = ChatAgentExecutor(base.factory, base.settings, base.run_id)
    assert "report_progress" not in executor.assembly.for_child().tool_keys
    assert "report_progress" not in ChatAgentExecutor(
        base.factory, base.settings, base.run_id, interactive=False
    ).assembly.tool_keys
    stats = json.loads(await executor.invoke("get_my_run_stats", {"days": 7}))
    before = await executor.budget_snapshot()
    payload = {"source_call_id": stats["audit_id"], "message": "已取得最近七天的运行次数，接下来核对失败记录。"}
    results = await asyncio.gather(*(executor.invoke("report_progress", payload) for _ in range(2)))
    reports = [json.loads(result) for result in results]
    assert [row["data"] for row in reports if row["ok"]] == [payload]
    assert [row["error_code"] for row in reports if not row["ok"]] == ["PROGRESS_ALREADY_REPORTED"]
    invalid = await executor.invoke("report_progress", {**payload, "source_call_id": str(uuid4())})
    assert json.loads(invalid)["error_code"] == "PROGRESS_SOURCE_INVALID"
    budget = await executor.budget_snapshot()
    assert budget.business_calls == before.business_calls
    assert "report_progress" in budget.exhausted
    calls = (await client.get(f"/api/runs/{base.run_id}/tool-calls")).json()
    assert [json.loads(call["result"]) for call in calls if call["tool_name"] == "report_progress"
            and call["status"] == "completed"] == [payload]

    after = await executor_for(app, client)
    another = ChatAgentExecutor(after.factory, after.settings, after.run_id)
    foreign = json.loads(await another.invoke("report_progress", payload))
    assert foreign["error_code"] == "PROGRESS_SOURCE_INVALID"
