"""真实 PostgreSQL 下的定时问答契约验证，模型使用可控替身。"""

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, MockTransport, Request, Response
from langchain_deepseek import ChatDeepSeek
from langchain_openai import ChatOpenAI
from pydantic import SecretStr
from sqlalchemy import delete, update

from app.agents.provider import ChatHistory, DeepSeekProvider
from app.channels.send_error import ChannelSendError
from app.connectors.base import ConnectorError
from app.connectors.rss import FeedEntry, FeedRead
from app.core.config import Settings
from app.main import create_app
from app.models.channel import ChannelAccount, ChannelPeer
from app.models.connector import Connector
from app.models.schedule import ScheduledTask
from app.schemas.model_profiles import EnterpriseModelOption
from tests.auth_helpers import add_identity, cleanup_identities

pytestmark = pytest.mark.integration
BACKEND_DIR = Path(__file__).resolve().parents[1]


class ScheduledProvider:
    """提供固定正文，验证调度链路而不调用真实模型。"""

    def __init__(self, reply: str = "定时回答。") -> None:
        """设置待验证的模型正文。

        Args:
            reply: 可控的模型回答。
        """
        self.reply = reply

    def validate(self) -> None:
        """测试替身始终可用。"""

    async def stream(self, history: ChatHistory) -> AsyncIterator[str]:
        """返回可断言的固定回答。

        Args:
            history: 已构建的对话历史。

        Yields:
            固定正文。
        """
        yield self.reply

    async def summarize(self, previous: str, history: ChatHistory, max_characters: int) -> str:
        """测试不触发摘要时返回占位摘要。

        Args:
            previous: 旧摘要。
            history: 新增历史。
            max_characters: 摘要预算。

        Returns:
            固定摘要。
        """
        return "定时摘要"


@pytest.fixture
async def schedules() -> AsyncIterator[tuple[FastAPI, AsyncClient]]:
    """仅在专用测试库运行，退出时清理本次身份与定时任务。

    Yields:
        应用与已登录客户端。
    """
    source = Settings()
    if not source.test_database_name:
        pytest.skip("未配置独立测试库")
    target = source.test_sqlalchemy_url
    assert target.database and target.database.endswith("_test")
    await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND_DIR,
        env={**os.environ, "EA_DATABASE_NAME": target.database},
        check=True,
    )
    settings = source.model_copy(
        update={
            "database_name": target.database,
            "environment": "test",
            "task_scheduler_enabled": False,
            "schedule_enabled": False,
        }
    )
    app = create_app(settings, ScheduledProvider())
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await add_identity(app, client)
            yield app, client
    await cleanup_identities(app)


async def new_conversation(client: AsyncClient, title: str = "SCHEDULE-TEST") -> str:
    """创建可清理的测试对话。

    Args:
        client: 已登录客户端。
        title: 对话标题。

    Returns:
        对话标识。
    """
    response = await client.post("/api/conversations", json={"title": title})
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def schedule_body(conversation_id: str, **changes: object) -> dict[str, object]:
    """构造默认定时任务输入。

    Args:
        conversation_id: 固定对话标识。
        changes: 覆盖字段。

    Returns:
        请求体。
    """
    body: dict[str, object] = {
        "name": "每日晨报",
        "prompt": "请总结今天的重点事项。",
        "conversation_id": conversation_id,
        "cron_expression": "0 9 * * *",
        "timezone": "Asia/Shanghai",
        "enabled": True,
        "push_to_wechat": False,
    }
    body.update(changes)
    return body


async def wait_terminal(client: AsyncClient, run_id: str, wait_seconds: float = 10) -> dict[str, object]:
    """等待后台生成进入终态。

    Args:
        client: 已登录客户端。
        run_id: 运行标识。
        wait_seconds: 最大等待秒数。

    Returns:
        终态快照。
    """
    deadline = monotonic() + wait_seconds
    while monotonic() < deadline:
        response = await client.get(f"/api/runs/{run_id}")
        assert response.status_code == 200, response.text
        snapshot: dict[str, object] = response.json()
        run = snapshot["run"]
        assert isinstance(run, dict)
        if run["status"] not in ("pending", "running"):
            return snapshot
        await asyncio.sleep(0.05)
    raise AssertionError("定时问答未在超时内完成")


async def test_schedule_crud_and_input_validation(schedules: tuple[FastAPI, AsyncClient]) -> None:
    """创建、列表、停用和删除均只作用于当前用户。"""
    app, client = schedules
    conversation_id = await new_conversation(client)
    created = await client.post("/api/schedules", json=schedule_body(conversation_id))
    assert created.status_code == 201, created.text
    item = created.json()
    assert item["conversation_id"] == conversation_id
    assert item["timezone"] == "Asia/Shanghai"
    assert item["next_run_at"] is not None
    assert item["enabled"] is True
    assert item["push_to_wechat"] is False

    listed = await client.get("/api/schedules")
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()] == [item["id"]]

    push_enabled = await client.post(
        f"/api/schedules/{item['id']}/wechat-push",
        json={"push_to_wechat": True},
    )
    assert push_enabled.status_code == 200, push_enabled.text
    assert push_enabled.json()["push_to_wechat"] is True
    assert push_enabled.json()["next_run_at"] == item["next_run_at"]

    disabled = await client.post(
        f"/api/schedules/{item['id']}",
        json=schedule_body(conversation_id, enabled=False, push_to_wechat=True),
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["next_run_at"] is None
    assert disabled.json()["push_to_wechat"] is True

    invalid_cron = await client.post(
        f"/api/schedules/{item['id']}", json=schedule_body(conversation_id, cron_expression="0 9 * *")
    )
    assert invalid_cron.status_code == 422
    assert invalid_cron.json()["error"]["code"] == "INVALID_CRON"

    invalid_timezone = await client.post(
        f"/api/schedules/{item['id']}", json=schedule_body(conversation_id, timezone="Asia/Not-A-Zone")
    )
    assert invalid_timezone.status_code == 422
    assert invalid_timezone.json()["error"]["code"] == "INVALID_TIMEZONE"

    deleted = await client.post(f"/api/schedules/{item['id']}/delete")
    assert deleted.status_code == 204
    assert (await client.get("/api/schedules")).json() == []


async def test_run_now_appends_to_fixed_conversation(schedules: tuple[FastAPI, AsyncClient]) -> None:
    """手动触发也在固定对话中新增成对消息，不创建新对话。"""
    app, client = schedules
    conversation_id = await new_conversation(client)
    created = await client.post(
        "/api/schedules",
        json=schedule_body(conversation_id, push_to_wechat=True),
    )
    schedule_id = created.json()["id"]

    first = await client.post(f"/api/schedules/{schedule_id}/run")
    assert first.status_code == 202, first.text
    first_snapshot = await wait_terminal(client, first.json()["run"]["id"])
    assert first_snapshot["run"]["status"] == "completed"
    assert first_snapshot["run"]["conversation_id"] == conversation_id
    assert first_snapshot["message"]["content"] == "定时回答。"
    delivery = await app.state.channel_service.repo.run_delivery(UUID(first.json()["run"]["id"]))
    assert delivery is not None
    assert delivery.conversation_id == UUID(conversation_id)
    assert delivery.schedule_id == UUID(schedule_id)
    assert delivery.schedule_name == "每日晨报"
    assert delivery.push_to_wechat is True

    second = await client.post(f"/api/schedules/{schedule_id}/run")
    assert second.status_code == 202, second.text
    await wait_terminal(client, second.json()["run"]["id"])

    messages = await client.get(f"/api/conversations/{conversation_id}/messages")
    items = messages.json()["items"]
    assert len(items) == 4
    assert [row["role"] for row in items] == ["user", "assistant", "user", "assistant"]
    assert items[0]["content"] == "请总结今天的重点事项。"


async def test_rss_schedule_without_tool_receipt_fails(schedules: tuple[FastAPI, AsyncClient]) -> None:
    """任务明示必须读取 RSS 时，模型直接编写简报不能触发成功投递。"""
    app, client = schedules
    app.state.chat_runtime.provider = ScheduledProvider("这是没有调用 RSS 的虚构简报。")
    conversation_id = await new_conversation(client)
    created = await client.post(
        "/api/schedules",
        json=schedule_body(conversation_id, prompt="每次先实际调用 rss__recent 查询，再生成今日简报。"),
    )
    assert created.status_code == 201, created.text

    started = await client.post(f"/api/schedules/{created.json()['id']}/run")
    assert started.status_code == 202, started.text
    run_id = started.json()["run"]["id"]
    snapshot = await wait_terminal(client, run_id)
    assert snapshot["run"]["status"] == "failed"
    assert snapshot["run"]["error_code"] == "RSS_SOURCE_NOT_VERIFIED"
    assert "虚构简报" not in snapshot["message"]["content"]
    calls = (await client.get(f"/api/runs/{run_id}/tool-calls")).json()
    assert not any(row["tool_name"] == "rss__recent" for row in calls)


@pytest.mark.parametrize(("failures", "compatible", "empty", "failover"), [
    (0, True, False, False), (0, True, True, False), (1, False, False, False), (2, True, False, False),
    (0, True, False, True),
])
async def test_rss_schedule_prefetches_current_results(
    schedules: tuple[FastAPI, AsyncClient], monkeypatch: pytest.MonkeyPatch,
    failures: int, compatible: bool, empty: bool, failover: bool,
) -> None:
    """定时简报在首个模型请求前有本轮审计，网络失败重试且不把旧消息交给模型。"""
    app, client = schedules
    registry = app.state.connector_registry
    entry = FeedEntry(
        "guid", "今日发布", "https://example.com/article", "订阅摘要", "Official",
        "https://example.com/feed", datetime.now(UTC).isoformat(), "pubDate",
    )
    feed_read = FeedRead([] if empty else [entry])
    reply = "今日暂无更新。" if empty else entry.title
    if failover:
        reply = f"**今日发布** [来源]({entry.url})"
    fetch = AsyncMock(return_value=feed_read)
    monkeypatch.setattr("app.connectors.rss.fetch_feed", fetch)
    runtime = app.state.chat_runtime
    model_requests: list[dict[str, object]] = []

    def model_response(request: Request) -> Response:
        """首个模型请求直接收到实际工具数据，即使模型本身不发工具调用。"""
        body = json.loads(request.content)
        model_requests.append(body)
        if failover and len(model_requests) == 1:
            return Response(402, json={"error": {"message": "quota"}})
        messages = body["messages"]
        tool_message = next(item for item in messages if item["role"] == "tool")
        receipt = json.loads(tool_message["content"])
        assert receipt["ok"] and receipt["data"]["returned_count"] == int(not empty)
        if not empty:
            assert receipt["data"]["items"][0]["url"] == entry.url
        assert receipt["audit_id"] == tool_message["tool_call_id"]
        assert not any("旧简报" in str(item.get("content")) for item in messages)
        payload = {
            "id": "rss-schedule-test", "object": "chat.completion.chunk", "created": 1,
            "model": "mimo-v2.6-pro" if compatible else "deepseek-chat",
            "choices": [{"index": 0, "delta": {"content": reply},
                                                     "finish_reason": "stop"}],
        }
        return Response(200, text=f"data: {json.dumps(payload)}\n\ndata: [DONE]\n\n",
                        headers={"Content-Type": "text/event-stream"})

    def model(**kwargs: object) -> ChatDeepSeek | ChatOpenAI:
        """模拟模型网络边界，保留真实 Agent 图与执行审计。"""
        model_class = ChatOpenAI if compatible else ChatDeepSeek
        return model_class(**kwargs, http_async_client=AsyncClient(transport=MockTransport(model_response)))

    try:
        assert (await client.post("/api/admin/connectors/rss/install")).status_code == 200
        assert (await client.put("/api/admin/connectors/rss/config", json={
            "config": {"feeds": [entry.feed_url]},
        })).status_code == 200
        assert (await client.post("/api/admin/connectors/rss/enabled", json={"enabled": True})).status_code == 200
        await registry.refresh("rss")
        connector = registry.resolve("rss")
        assert connector is not None
        await connector.aclose()
        fetch.reset_mock()
        fetch.side_effect = [ConnectorError("timeout", "timeout") for _ in range(failures)] + [feed_read]
        conversation_id = await new_conversation(client)
        runtime.provider = ScheduledProvider("旧简报内容")
        historical = await client.post(f"/api/conversations/{conversation_id}/runs", json={
            "content": "旧简报", "idempotency_key": "rss-old-history",
        })
        assert historical.status_code == 202
        await wait_terminal(client, historical.json()["run"]["id"])
        monkeypatch.setattr("langchain_openai.ChatOpenAI" if compatible else "langchain_deepseek.ChatDeepSeek", model)
        runtime.settings.llm_provider = "openai_compatible" if compatible else "deepseek"
        runtime.settings.llm_model = "mimo-v2.6-pro"
        runtime.settings.llm_base_url = "https://api.xiaomimimo.com/v1"
        runtime.settings.llm_api_key = SecretStr("test-only")
        runtime.settings.deepseek_api_key = SecretStr("test-only")
        runtime.provider = DeepSeekProvider(runtime.settings)
        prompt = ("生成今天的中文 RSS 每日简报。每次先实际调用 rss__recent 查询当前已配置订阅源过去 24 小时的更新，"
                  "hours=24，limit=20。仅根据本次工具结果挑选最多 5 条。")
        body = schedule_body(conversation_id, prompt=prompt)
        if failover:
            body.update(push_channels=["ilink", "qq"], push_to_wechat=True)
            option = EnterpriseModelOption(id=uuid4(), name="备用", model_id="backup-chat")
            spare = runtime.settings.model_copy(update={"llm_model": option.model_id})
            models = AsyncMock(return_value=[option])
            monkeypatch.setattr(runtime.config_service, "list_open_enterprise_models", models)
            resolve = AsyncMock(return_value=spare)
            monkeypatch.setattr(runtime.config_service, "settings_for_enterprise_profile", resolve)
            channels = app.state.channel_runtime
            monkeypatch.setattr(channels, "_enabled", lambda: True)
            send = AsyncMock(side_effect=[ChannelSendError("rate_limited", retryable=True), None])
            monkeypatch.setattr(channels.handler.ilink, "send_text", send)
        created = await client.post("/api/schedules", json=body)
        assert created.status_code == 201, created.text
        if failover:
            async with app.state.database.session_factory.begin() as session:
                task = await session.get(ScheduledTask, UUID(created.json()["id"]))
                assert task
                for channel in ("ilink", "qq"):
                    account = ChannelAccount(
                        user_id=task.owner_user_id, workspace_id=task.workspace_id,
                        channel_type=channel, ilink_user_id=uuid4().hex,
                    )
                    session.add(account)
                    await session.flush()
                    session.add(ChannelPeer(
                        account_id=account.id, workspace_id=task.workspace_id, peer_id=account.ilink_user_id,
                        context_token="local", last_inbound_at=datetime.now(UTC) - timedelta(hours=30),
                    ))
        started = await client.post(f"/api/schedules/{created.json()['id']}/run")
        assert started.status_code == 202, started.text
        run_id = started.json()["run"]["id"]
        snapshot = await wait_terminal(client, run_id, wait_seconds=30)
        calls = (await client.get(f"/api/runs/{run_id}/tool-calls")).json()
        rss_calls = [row for row in calls if row["tool_name"] == "rss__recent"]
        assert len(rss_calls) == min(failures + 1, 2)
        assert fetch.await_count == min(failures + 1, 2)
        if failures == 2:
            assert snapshot["run"]["status"] == "failed", snapshot
            assert snapshot["run"]["error_code"] == "TOOL_TIMEOUT"
            assert not model_requests
            assert all(row["status"] == "failed" for row in rss_calls)
        else:
            assert snapshot["run"]["status"] == "completed", snapshot
            assert snapshot["message"]["content"] == reply
            assert len(model_requests) == (2 if failover else 1)
            assert sum(row["status"] == "completed" for row in rss_calls) == 1
            if failover:
                assert model_requests[-1]["model"] == "backup-chat"
                for _ in range(50):
                    view = (await client.get(f"/api/schedules/{created.json()['id']}")).json()
                    if view["deliveries"].get("qq"):
                        break
                    await asyncio.sleep(0.1)
                assert view["generation_status"] == "completed" and view["generation_model"] == "backup-chat"
                assert view["deliveries"] == {"ilink": "outside_window", "qq": "sent"}, view
                assert send.await_count == 2
                text = send.await_args.args[-1]
                assert "今日发布" in text and entry.url not in text and text.count("/chat/") == 1
                await channels.on_run_finished(UUID(run_id))
                assert send.await_count == 2
    finally:
        async with app.state.database.session_factory.begin() as session:
            await session.execute(delete(Connector).where(Connector.key == "rss"))
        await registry.refresh("rss")


async def test_rss_schedule_requires_authorized_tool(schedules: tuple[FastAPI, AsyncClient]) -> None:
    """缺少 RSS 工具授权时直接给出配置原因，避免模型生成虚构简报。"""
    app, client = schedules
    runtime = app.state.chat_runtime
    runtime.settings.deepseek_api_key = SecretStr("test-only")
    runtime.provider = DeepSeekProvider(runtime.settings)
    conversation_id = await new_conversation(client)
    prompt = "生成 RSS 简报，调用 rss__recent，hours=24，limit=20。仅根据本次工具结果总结。"
    created = await client.post("/api/schedules", json=schedule_body(conversation_id, prompt=prompt))
    assert created.status_code == 201, created.text
    run = await client.post(f"/api/schedules/{created.json()['id']}/run")
    assert run.status_code == 202, run.text
    run_id = run.json()["run"]["id"]
    snapshot = await wait_terminal(client, run_id)
    assert snapshot["run"]["status"] == "failed", snapshot
    assert snapshot["run"]["error_code"] == "RSS_TOOL_UNAVAILABLE"
    calls = (await client.get(f"/api/runs/{run_id}/tool-calls")).json()
    assert not any(row["tool_name"] in {"rss__recent", "model_request"} for row in calls)


async def test_unverified_schedule_edit_and_knowledge_source_fail(schedules: tuple[FastAPI, AsyncClient]) -> None:
    """没有本轮工具回执时，不把写入和知识库检索说成已完成。"""
    app, client = schedules
    conversation_id = await new_conversation(client)
    cases = (
        (
            "帮我更新开启推送吧",
            "定时任务已成功开启微信推送，修改后配置已生效。",
            "SCHEDULE_CHANGE_NOT_VERIFIED",
        ),
        (
            "今天的 RSS 简报是什么？",
            "本次自动附带的知识库资料是《旧文件.pdf》。",
            "KNOWLEDGE_SOURCE_NOT_VERIFIED",
        ),
    )
    for index, (question, reply, expected_code) in enumerate(cases):
        app.state.chat_runtime.provider = ScheduledProvider(reply)
        started = await client.post(
            f"/api/conversations/{conversation_id}/runs",
            json={"content": question, "idempotency_key": f"evidence-guard-{index}"},
        )
        assert started.status_code == 202, started.text
        snapshot = await wait_terminal(client, started.json()["run"]["id"])
        assert snapshot["run"]["status"] == "failed"
        assert snapshot["run"]["error_code"] == expected_code
        assert reply not in snapshot["message"]["content"]


async def test_enabled_fund_connector_runs_in_chat_and_schedule(
    schedules: tuple[FastAPI, AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """在真实测试库验证安装、注册、两种运行入口和免认证状态。"""
    app, client = schedules
    key = "fund_market"
    tool = "fund_market__fund_nav"

    def fund_rows(method: str, arguments: dict[str, str]) -> list[dict[str, object]]:
        """替换行情网络边界，保持真实解析和工具执行流程。"""
        assert method == "fund_open_fund_info_em" and arguments["symbol"] == "110022"
        return [{"净值日期": "2026-11-17", "单位净值": 3.027}]

    def model_response(request: Request) -> Response:
        """模型先调用基金工具，再根据真实工具结果生成简报。"""
        body = json.loads(request.content)
        assert tool in {item["function"]["name"] for item in body["tools"]}
        tool_result = next((item["content"] for item in body["messages"] if item["role"] == "tool"), None)
        if tool_result is None:
            delta = {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "fund-quote",
                        "type": "function",
                        "function": {"name": tool, "arguments": '{"code":"110022","limit":1}'},
                    }
                ]
            }
            finish = "tool_calls"
        else:
            result = json.loads(tool_result)
            assert result["ok"] and result["data"]["data_kind"] == "published_nav"
            assert result["data"]["points"][0]["unit_nav"] == 3.027
            delta, finish = {"content": "110022 最新披露单位净值 3.027。"}, "stop"
        payload = {
            "id": "fund-schedule-test",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "deepseek-chat",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        return Response(
            200, text=f"data: {json.dumps(payload)}\n\ndata: [DONE]\n\n", headers={"Content-Type": "text/event-stream"}
        )

    def model(**kwargs: object) -> ChatDeepSeek:
        """为每次运行提供独立客户端，由供应商适配器负责关闭。"""
        return ChatDeepSeek(**kwargs, http_async_client=AsyncClient(transport=MockTransport(model_response)))

    monkeypatch.setattr("app.connectors.fund_market._akshare_rows", fund_rows)
    monkeypatch.setattr("langchain_deepseek.ChatDeepSeek", model)
    runtime = app.state.chat_runtime
    runtime.settings.deepseek_api_key = SecretStr("test-only")
    runtime.provider = DeepSeekProvider(runtime.settings)
    try:
        templates = (await client.get("/api/connectors-builtin")).json()
        assert any(item["key"] == key and not item["installed"] for item in templates)
        installed = await client.post(f"/api/admin/connectors/{key}/install")
        assert installed.status_code == 200 and installed.json()["status"] == "disabled"
        assert not installed.json()["config_fields"]
        enabled = await client.post(f"/api/admin/connectors/{key}/enabled", json={"enabled": True})
        assert enabled.status_code == 200 and enabled.json()["auth_status"] == "not_required"
        assert len(enabled.json()["tools"]) == 3

        question = "请调用基金行情工具查 110022 的最新净值。"
        conversation = await new_conversation(client)
        run = await client.post(
            f"/api/conversations/{conversation}/runs",
            json={"content": question, "idempotency_key": "fund-chat-test"},
        )
        assert run.status_code == 202, run.text
        created = await client.post("/api/schedules", json=schedule_body(conversation, prompt=question))
        assert created.status_code == 201, created.text
        first = await wait_terminal(client, run.json()["run"]["id"])
        assert first["run"]["status"] == "completed", json.dumps(first, ensure_ascii=False)

        scheduled = await client.post(f"/api/schedules/{created.json()['id']}/run")
        assert scheduled.status_code == 202, scheduled.text
        scheduled_id = scheduled.json()["run"]["id"]
        for snapshot in (first, await wait_terminal(client, scheduled_id)):
            assert snapshot["run"]["status"] == "completed", json.dumps(snapshot, ensure_ascii=False)
            assert snapshot["message"]["content"] == "110022 最新披露单位净值 3.027。"
            run_id = snapshot["run"]["id"]
            calls = (await client.get(f"/api/runs/{run_id}/tool-calls")).json()
            assert any(row["tool_name"] == tool and row["status"] == "completed" for row in calls)

        detail = (await client.get(f"/api/connectors/{key}")).json()
        assert detail["status"] == "connected" and detail["auth_status"] == "not_required"
        disabled = await client.post(f"/api/admin/connectors/{key}/enabled", json={"enabled": False})
        assert disabled.status_code == 200 and not disabled.json()["enabled"]
        assert tool not in runtime.assembler.default_assembly().tool_keys
    finally:
        async with app.state.database.session_factory.begin() as session:
            await session.execute(delete(Connector).where(Connector.key == key))
        await app.state.connector_registry.refresh(key)


async def test_due_claim_advances_schedule_and_skips_disabled(schedules: tuple[FastAPI, AsyncClient]) -> None:
    """到期领取先推进下一次时间，并记录真实运行；停用任务不再领取。"""
    app, client = schedules
    conversation_id = await new_conversation(client)
    created = await client.post("/api/schedules", json=schedule_body(conversation_id, cron_expression="*/5 * * * *"))
    schedule_id = UUID(created.json()["id"])
    past = datetime.now(UTC) - timedelta(minutes=1)
    async with app.state.database.session_factory.begin() as session:
        await session.execute(update(ScheduledTask).where(ScheduledTask.id == schedule_id).values(next_run_at=past))

    assert await app.state.schedule_runtime.run_due_once() is True
    rows = (await client.get("/api/schedules")).json()
    row = rows[0]
    assert row["last_status"] == "started"
    assert row["last_run_id"] is not None
    assert datetime.fromisoformat(row["next_run_at"]) > past
    snapshot = await wait_terminal(client, row["last_run_id"])
    assert snapshot["run"]["status"] == "completed"

    disabled = await client.post(f"/api/schedules/{schedule_id}", json=schedule_body(conversation_id, enabled=False))
    assert disabled.status_code == 200
    async with app.state.database.session_factory.begin() as session:
        await session.execute(update(ScheduledTask).where(ScheduledTask.id == schedule_id).values(next_run_at=past))
    assert await app.state.schedule_runtime.run_due_once() is False


async def test_calendar_skips_backlog_on_holiday_and_resumes_known_year(
    schedules: tuple[FastAPI, AsyncClient],
) -> None:
    """休市日不会补跑，补齐公告后任务自动回到到期队列。"""
    app, client = schedules
    conversation_id = await new_conversation(client)
    created = await client.post("/api/schedules", json=schedule_body(conversation_id, calendar_mode="cn_a_share"))
    assert created.status_code == 201, created.text
    schedule_id = UUID(created.json()["id"])
    store = app.state.schedule_runtime.store
    async with app.state.database.session_factory.begin() as session:
        await session.execute(
            update(ScheduledTask).where(ScheduledTask.id == schedule_id).values(
                next_run_at=datetime(2026, 9, 30, 1, tzinfo=UTC), calendar_waiting_year=None
            )
        )
    assert await store.claim_due(datetime(2026, 10, 1, 1, tzinfo=UTC)) is None
    item = (await client.get(f"/api/schedules/{schedule_id}")).json()
    assert datetime.fromisoformat(item["next_run_at"]) == datetime(2026, 10, 8, 1, tzinfo=UTC)
    async with app.state.database.session_factory.begin() as session:
        await session.execute(
            update(ScheduledTask).where(ScheduledTask.id == schedule_id).values(
                next_run_at=None, calendar_waiting_year=2026
            )
        )
    assert await store.claim_due(datetime(2026, 10, 8, 0, tzinfo=UTC)) is None
    claimed = await store.claim_due(datetime(2026, 10, 8, 1, tzinfo=UTC))
    assert claimed is not None and claimed.schedule_id == schedule_id


async def test_schedule_hidden_from_other_user(schedules: tuple[FastAPI, AsyncClient]) -> None:
    """定时任务按用户隔离，其他用户不能读取、修改或触发。"""
    app, client = schedules
    conversation_id = await new_conversation(client)
    created = await client.post("/api/schedules", json=schedule_body(conversation_id))
    schedule_id = created.json()["id"]

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as other:
        await add_identity(app, other)
        assert (await other.get("/api/schedules")).json() == []
        updated = await other.post(f"/api/schedules/{schedule_id}", json=schedule_body(conversation_id))
        assert updated.status_code == 404
        triggered = await other.post(f"/api/schedules/{schedule_id}/run")
        assert triggered.status_code == 404
