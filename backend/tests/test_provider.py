"""使用真实 Deep Agents 图与模拟 HTTP 传输验证 SDK 适配。"""

import json

import httpx
import pytest

from app.agents.llm import create_llm
from app.agents.provider import DeepSeekProvider
from app.capabilities.prompts import SAFETY_RULES
from app.core.config import Settings
from app.core.errors import ApplicationError


def test_missing_model_key() -> None:
    """未配置密钥时不能静默使用测试回复。"""
    provider = DeepSeekProvider(Settings(_env_file=None, deepseek_api_key=""))
    with pytest.raises(ApplicationError, match="API 配置"):
        provider.validate()


@pytest.mark.parametrize("provider_name", ["deepseek", "openai_compatible"])
async def test_closing_one_model_keeps_other_runs_open(provider_name: str) -> None:
    """停止一条生成后，同供应商的其他运行仍可发送请求。"""
    settings = Settings(
        _env_file=None, llm_provider=provider_name, deepseek_api_key="test-only", llm_model="fixture-model"
    )
    first = create_llm(settings, streaming=True)
    second = create_llm(settings, streaming=True)
    try:
        await first.root_async_client.close()
        first.root_client.close()
        assert not second.root_async_client.is_closed()
        assert not second.root_client.is_closed()
    finally:
        await second.root_async_client.close()
        second.root_client.close()


@pytest.mark.parametrize("finish_reason", ["stop", "length", "tool_calls", "empty_closing"])
@pytest.mark.parametrize("provider_name", ["deepseek", "openai_compatible", "mimo"])
async def test_real_sdk_stream_with_mock_http(
    monkeypatch: pytest.MonkeyPatch, finish_reason: str, provider_name: str
) -> None:
    """运行真实图和供应商 SDK，确认流式正文及工具禁用行为。

    Args:
        monkeypatch: 替换网络传输而非替换 Agent 图。
        finish_reason: 供应商报告的结束原因。
        provider_name: 当前部署的 LLM 供应商。
    """
    from langchain_deepseek import ChatDeepSeek
    from langchain_openai import ChatOpenAI

    captured: list[dict] = []
    compatible = provider_name != "deepseek"
    mimo = provider_name == "mimo"
    sdk = ChatOpenAI if compatible else ChatDeepSeek
    expected_model = "mimo-v2.6-pro" if mimo else "fixture-model" if compatible else "deepseek-flash"

    def transport(request: httpx.Request) -> httpx.Response:
        """返回供应商格式的 SSE，不访问网络。

        Args:
            request: SDK 发送的请求。

        Returns:
            模拟流式 HTTP 响应。
        """
        body = json.loads(request.content)
        captured.append(body)
        expected_host = "api.xiaomimimo.com" if mimo else "local-llm.invalid" if compatible else "api.deepseek.com"
        assert request.url.host == expected_host
        assert request.headers["Authorization"] == ("Bearer compatible-test" if compatible else "Bearer test-only")
        assert request.url.path == ("/v1/chat/completions" if compatible else "/chat/completions")
        assert not body.get("tools")
        assert body["stream"] is True
        assert body["model"] == expected_model
        assert body.get("thinking") == (None if compatible and not mimo else {"type": "disabled"})
        chunks = []
        for content, finish in [("你好", None), ("，世界", None), ("", finish_reason)]:
            if finish_reason == "empty_closing":
                content, finish = "", "stop" if finish else None
            chunk = {
                "id": "test-stream",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": expected_model,
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": content}, "finish_reason": finish}],
            }
            if finish_reason == "tool_calls":
                chunk["choices"][0]["delta"] = (
                    {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call-1",
                                "type": "function",
                                "function": {"name": "task", "arguments": "{}"},
                            }
                        ]
                    }
                    if not chunks
                    else {}
                )
            chunks.append("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n")
        return httpx.Response(
            200, text="".join(chunks) + "data: [DONE]\n\n", headers={"Content-Type": "text/event-stream"}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:

        def model(**kwargs: object) -> ChatOpenAI | ChatDeepSeek:
            """给真实 SDK 注入测试传输。

            Args:
                kwargs: 适配层的模型配置。

            Returns:
                带模拟网络的模型。
            """
            return sdk(**kwargs, http_async_client=client)

        monkeypatch.setattr("langchain_openai.ChatOpenAI" if compatible else "langchain_deepseek.ChatDeepSeek", model)
        provider = DeepSeekProvider(
            Settings(
                _env_file=None,
                deepseek_api_key="test-only",
                llm_provider="openai_compatible" if compatible else "deepseek",
                llm_base_url="https://api.xiaomimimo.com/v1" if mimo else "http://local-llm.invalid/v1",
                llm_model=expected_model,
                llm_api_key="compatible-test",
            )
        )
        provider.validate()
        if finish_reason == "empty_closing":
            from unittest.mock import AsyncMock, Mock

            from app.capabilities.spec import AgentAssembly
            from app.services.tool_budget import ToolBudgetSnapshot
            from app.services.tools import ToolExecutor

            executor = Mock(spec=ToolExecutor)
            executor.assembly = AgentAssembly(None, "empty", 1, "", expected_model, (), (), {}, False, False)
            executor.budget_snapshot = AsyncMock(return_value=ToolBudgetSnapshot(frozenset(), True, 30, 1))
            provider.tool_executor = executor
        previews: list[str] = []
        stream = provider.stream([("user", "你好")], on_preview=previews.append)
        if finish_reason == "empty_closing":
            assert not [part async for part in stream]
            return
        if finish_reason == "tool_calls":
            with pytest.raises(ApplicationError, match="不支持执行工具"):
                _ = [part async for part in stream]
            assert not any(previews)
            return
        if finish_reason == "length":
            partial: list[str] = []
            with pytest.raises(ApplicationError, match="模型回答达到长度限制"):
                async for part in stream:
                    partial.append(part)
            assert "".join(partial) == "你好，世界"
            return
        output = "".join([part async for part in stream])
    assert output == "你好，世界"
    assert [part for part in previews if part] == ["你好", "你好，世界"]
    assert previews[-1] == ""
    assert len(captured) == 1
    assert captured[0]["messages"][-1] == {"role": "user", "content": "你好"}
    prompt = str(captured[0]["messages"][0]["content"])
    assert "本次没有可用工具" in prompt and SAFETY_RULES in prompt
    assert "write_todos" not in prompt and "general-purpose" not in prompt


@pytest.mark.parametrize("finish_reason", ["stop", "length", "tool_calls"])
async def test_summary_sdk_uses_nonstreaming_call(monkeypatch: pytest.MonkeyPatch, finish_reason: str) -> None:
    """摘要使用独立非流式调用，拒绝截断或工具返回。

    Args:
        monkeypatch: 替换网络传输。
        finish_reason: 供应商返回的结束原因。
    """
    from langchain_deepseek import ChatDeepSeek

    captured: list[dict] = []

    def transport(request: httpx.Request) -> httpx.Response:
        """生成摘要完成响应。

        Args:
            request: SDK 请求。

        Returns:
            无网络的供应商响应。
        """
        body = json.loads(request.content)
        captured.append(body)
        assert not body.get("stream") and not body.get("tools")
        assert body["thinking"] == {"type": "disabled"}
        message = {"role": "assistant", "content": "保留项目代号与用户约定。"}
        if finish_reason == "tool_calls":
            message["tool_calls"] = [
                {"id": "call-1", "type": "function", "function": {"name": "task", "arguments": "{}"}}
            ]
        return httpx.Response(
            200,
            json={
                "id": "summary",
                "object": "chat.completion",
                "created": 1,
                "model": "deepseek-flash",
                "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:

        def model(**kwargs: object) -> ChatDeepSeek:
            """注入模拟传输。

            Args:
                kwargs: 模型初始化参数。

            Returns:
                真实供应商适配器。
            """
            return ChatDeepSeek(**kwargs, http_async_client=client)

        monkeypatch.setattr("langchain_deepseek.ChatDeepSeek", model)
        provider = DeepSeekProvider(Settings(_env_file=None, deepseek_api_key="test-only"))
        if finish_reason != "stop":
            with pytest.raises(ApplicationError):
                await provider.summarize("旧摘要", [("user", "项目代号")], 200)
        else:
            assert await provider.summarize("旧摘要", [("user", "项目代号")], 200) == "保留项目代号与用户约定。"
    assert len(captured) == 1
    assert "200" in captured[0]["messages"][0]["content"]
    assert "旧摘要" in captured[0]["messages"][1]["content"]
    assert "项目代号" in captured[0]["messages"][2]["content"]
