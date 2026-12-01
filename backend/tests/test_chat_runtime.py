"""不访问数据库的执行生命周期与取消竞态测试。"""

import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from app.agents.context_types import ContextMessage, ContextState
from app.agents.provider import ChatHistory, DeepSeekProvider
from app.core.config import Settings
from app.core.database import Database
from app.core.errors import ApplicationError
from app.schemas.auth import ResourceScope
from app.services.agent_assembler import AgentAssembler
from app.services.chat_agent import ChatAgentExecutor
from app.services.chat_runtime import ChatRuntime
from app.services.chat_store import ChatStore
from app.services.tool_budget import ToolBudgetSnapshot


class TextProvider:
    """生成受控文本。"""

    def validate(self) -> None:
        """测试替身始终已配置。"""

    async def stream(self, history: ChatHistory) -> AsyncIterator[str]:
        """输出超过配置上限的片段。

        Args:
            history: 执行输入。

        Yields:
            边界测试正文。
        """
        yield "字" * 1001


@pytest.fixture
async def runtime() -> AsyncIterator[ChatRuntime]:
    """替换持久化边界，保留真实任务调度与退出逻辑。

    Yields:
        独立测试执行器。
    """
    settings = Settings(_env_file=None, environment="test", model_output_characters=1000)
    database = Database(settings)
    runtime = ChatRuntime(database, settings, TextProvider())
    assembly = runtime.assembler.default_assembly()
    runtime.assembler = AsyncMock(spec=AgentAssembler)
    runtime.assembler.assemble_for_run.return_value = assembly
    runtime.store = AsyncMock(spec=ChatStore)
    runtime.store.begin_run.return_value = ContextState(uuid4(), "", 0, 0, [ContextMessage(1, "user", "问题")])
    runtime.store.snapshot.return_value = SimpleNamespace(run=SimpleNamespace(status="cancelled"))
    try:
        yield runtime
    finally:
        await runtime.close()
        await database.close()


async def test_output_limit_preserves_partial_answer(runtime: ChatRuntime) -> None:
    """超长输出保存上限以内的正文并标记失败。

    Args:
        runtime: 测试执行器。
    """
    run_id = uuid4()
    await runtime._execute(run_id, "request")
    runtime.store.finish.assert_awaited_once_with(
        run_id, "字" * 1000, "failed", "OUTPUT_TOO_LONG", "回答超过长度限制，请缩小问题范围", clarification=None
    )


@pytest.mark.parametrize(
    ("cause", "code", "message"),
    [
        (ValueError("private metadata"), "AGENT_ASSEMBLY_FAILED", "无法加载本次运行的 Agent 能力配置"),
        (ApplicationError("ACCESS_REVOKED", "权限已失效", 403), "ACCESS_REVOKED", "权限已失效"),
    ],
)
async def test_assembly_failure_stops_generation(
    runtime: ChatRuntime, monkeypatch: pytest.MonkeyPatch, cause: Exception, code: str, message: str
) -> None:
    """能力无法确认时，运行必须在生成上下文和执行工具之前失败。

    Args:
        runtime: 测试执行器。
        monkeypatch: 隔离上下文构建与模型调用。
        cause: 装配失败原因。
        code: 预期公开错误码。
        message: 预期公开错误信息。
    """
    run_id = uuid4()
    runtime.assembler.assemble_for_run.side_effect = cause
    build = AsyncMock()
    stream = Mock()
    monkeypatch.setattr("app.services.chat_runtime.ContextBuilder.build", build)
    monkeypatch.setattr(runtime.provider, "stream", stream)
    await runtime._execute(run_id, "request")
    runtime.store.finish.assert_awaited_once_with(run_id, "", "failed", code, message, clarification=None)
    runtime.assembler.default_assembly.assert_not_called()
    build.assert_not_awaited()
    stream.assert_not_called()


async def test_unclaimed_run_does_not_call_model(runtime: ChatRuntime) -> None:
    """终态或已被领取的运行不会重复生成。

    Args:
        runtime: 测试执行器。
    """
    runtime.store.begin_run.return_value = None
    await runtime._execute(uuid4(), "request")
    runtime.store.finish.assert_not_awaited()


async def test_cancel_before_coroutine_starts(runtime: ChatRuntime) -> None:
    """任务尚未获得执行机会时也必须提交取消终态。

    Args:
        runtime: 测试执行器。
    """
    run_id = uuid4()
    runtime.store.snapshot.return_value = SimpleNamespace(
        run=SimpleNamespace(status="pending"), message=SimpleNamespace(content="已保存")
    )
    runtime.schedule(run_id, "request")
    first = runtime.tasks[run_id]
    runtime.schedule(run_id, "duplicate")
    assert runtime.tasks[run_id] is first
    await runtime.cancel(run_id)
    runtime.store.finish.assert_awaited_once_with(run_id, "已保存", "cancelled")
    assert not runtime.tasks


async def test_cancel_without_owned_task(runtime: ChatRuntime) -> None:
    """提交成功后尚未分发的运行仍可取消。

    Args:
        runtime: 测试执行器。
    """
    run_id = uuid4()
    runtime.store.snapshot.return_value = SimpleNamespace(
        run=SimpleNamespace(status="running"), message=SimpleNamespace(content="部分文本")
    )
    await runtime.cancel(run_id)
    runtime.store.finish.assert_awaited_once_with(run_id, "部分文本", "cancelled")


async def test_shutdown_rejects_new_requests(runtime: ChatRuntime) -> None:
    """退出后不再创建或恢复新任务。

    Args:
        runtime: 测试执行器。
    """
    await runtime.close()
    with pytest.raises(ApplicationError, match="服务正在退出"):
        await runtime.ensure_ready()


@pytest.mark.parametrize("entry", ["web", "channel", "scheduled"])
async def test_model_question_ends_graph_or_falls_back_for_channel(
    runtime: ChatRuntime, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    """以真实 SDK 图检查澄清停止、同批动作隔离、渠道文本与后台能力裁剪。

    Args:
        runtime: 隔离数据库持久化的运行器。
        monkeypatch: 用受控 SSE 替换供应商传输。
        entry: 接收本轮结果的入口。
    """
    from langchain_deepseek import ChatDeepSeek

    question = "通知面向哪些员工？"
    options = ["总部", "分公司"]
    attempts = 0
    opened = AsyncMock(return_value=(uuid4(), True))
    monkeypatch.setattr(ChatAgentExecutor, "_begin", opened)
    monkeypatch.setattr(ChatAgentExecutor, "_finish", AsyncMock())
    monkeypatch.setattr(ChatAgentExecutor, "progress", AsyncMock())
    scope = ResourceScope(uuid4(), uuid4())
    monkeypatch.setattr(ChatAgentExecutor, "_scope_row", AsyncMock(return_value=(scope, uuid4())))
    monkeypatch.setattr(
        ChatAgentExecutor, "budget_snapshot", AsyncMock(return_value=ToolBudgetSnapshot(frozenset(), False, 0, 0))
    )
    runtime.settings = runtime.settings.model_copy(update={"deepseek_api_key": SecretStr("test-only")})
    runtime.provider = DeepSeekProvider(runtime.settings)
    monkeypatch.setattr(runtime.config_service, "settings_for_run", AsyncMock(return_value=runtime.settings))
    runtime.store.agent_context.return_value = ""

    async def transport(request: httpx.Request) -> httpx.Response:
        """同批发出询问及业务工具请求，确保等待用户期间不会继续运行。"""
        nonlocal attempts
        attempts += 1
        names = {row["function"]["name"] for row in json.loads(request.content)["tools"]}
        delta: dict[str, Any] = {"content": "已完成可核实的部分。"}
        if entry == "scheduled":
            assert "ask_user" not in names
        else:
            assert "ask_user" in names
            calls = [("get_my_run_stats", {"days": 7}),
                     ("ask_user", {"question": question, "mode": "multiple", "options": options})]
            delta = {"content": "未确认的临时文字", "tool_calls": [
                {"id": f"call-{idx}", "type": "function", "index": idx,
                 "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}
                for idx, (name, args) in enumerate(calls)
            ]}
        payload = {"id": "qa", "object": "chat.completion.chunk", "created": 1, "model": "test",
                   "choices": [{"index": 0, "delta": delta,
                                "finish_reason": "tool_calls" if "tool_calls" in delta else "stop"}]}
        return httpx.Response(200, text="data: " + json.dumps(payload) + "\n\ndata: [DONE]\n\n",
                              headers={"Content-Type": "text/event-stream"})

    def model(**kwargs: Any) -> ChatDeepSeek:
        """运行真实模型适配器，用内存 HTTP 替身避免外部请求。"""
        return ChatDeepSeek(**kwargs, http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(transport)))

    monkeypatch.setattr("langchain_deepseek.ChatDeepSeek", model)
    await runtime._execute(uuid4(), "chat", scheduled=entry == "scheduled", text_channel=entry == "channel")
    finished = runtime.store.finish.await_args
    assert finished.args[2:] == ("completed", None, None)
    assert attempts == 1
    names = [call.args[0] for call in opened.await_args_list]
    assert names == (["model_request"] if entry == "scheduled" else ["model_request", "ask_user"])
    assert "未确认的临时文字" not in finished.args[1]
    if entry == "web":
        assert finished.args[1] == question
        assert finished.kwargs["clarification"].options == options
    else:
        assert finished.kwargs["clarification"] is None
        if entry == "channel":
            assert "1. 总部\n2. 分公司" in finished.args[1]
