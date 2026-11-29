"""公开资料工具的真实数据库装配、审计与权限回归，上游正文使用受控数据。"""

import json
from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.capabilities.builtins import source_reading as sources
from app.core.errors import ApplicationError
from app.models.conversation import Run
from app.models.tool_call import ToolCall
from app.schemas.chat import RunCreate
from app.services.public_http import PublicResponse
from app.services.tools import ToolExecutor
from tests.test_chat_integration import ControlledProvider, new_conversation
from tests.test_chat_integration import chat as chat
from tests.test_source_reading import SHA, file_data

pytestmark = pytest.mark.integration


async def test_default_source_tools_execute_and_persist_safe_audits(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """默认助手无需绑定个人账号，源码正文进入结果但不复制到审计表。"""
    app, client, _ = chat
    runtime = app.state.chat_runtime
    snapshot = await runtime.create_run(
        UUID(await new_conversation(client)),
        RunCreate(content="分析公开项目的实现", idempotency_key="source-tools"), app.state.test_scope,
    )
    await runtime.store.begin_run(snapshot.run.id)
    registry = app.state.tool_registry
    keys = {"read_web_page", "github_list_files", "github_read_file"}
    factory = app.state.database.session_factory
    async with factory() as session:
        run = await session.get(Run, snapshot.run.id)
        assert run is not None
        assert keys <= {tool["key"] for tool in run.agent_snapshot["tools"]}
    executor = ToolExecutor(factory, runtime.settings, snapshot.run.id, registry=registry)
    monkeypatch.setattr(sources, "fetch_public", AsyncMock(return_value=PublicResponse(
        "https://example.com/article", "text/plain", b"article-body-not-in-audit", "utf-8",
    )))
    monkeypatch.setattr(sources, "_github_json", AsyncMock(side_effect=[
        [{"path": "src/main.py", "type": "file", "size": 30}],
        file_data("source-body-not-in-audit\nreturn True"),
    ]))
    results = [
        json.loads(await executor.invoke("read_web_page", {"url": "https://example.com/article"})),
        json.loads(await executor.invoke("github_list_files", {"repository": "o/r", "ref": SHA})),
        json.loads(await executor.invoke("github_read_file", {"repository": "o/r", "ref": SHA, "path": "src/main.py"})),
    ]
    assert all(result["ok"] for result in results), results
    assert "source-body-not-in-audit" in results[-1]["data"]["content"]
    assert results[-1]["data"]["url"].endswith("#L1-L2")
    async with factory() as session:
        audits = (await session.scalars(select(ToolCall).where(ToolCall.run_id == snapshot.run.id))).all()
        assert len(audits) == 3 and all(audit.status == "completed" for audit in audits)
        assert all("not-in-audit" not in (audit.result or "") for audit in audits)
        source = next(audit for audit in audits if audit.tool_name == "github_read_file")
        assert json.loads(source.result or "{}")["commit"] == SHA

    # 执行器仍按本次能力快照裁剪；注册表存在工具不能让自定义助手越权调用。
    limited = replace(executor.assembly, tools=tuple(t for t in executor.assembly.tools if t.key != "github_read_file"))
    restricted = ToolExecutor(factory, runtime.settings, snapshot.run.id, registry=registry, assembly=limited)
    with pytest.raises(ApplicationError) as caught:
        await restricted.invoke("github_read_file", {"repository": "o/r", "path": "x"})
    assert caught.value.code == "TOOL_NOT_ALLOWED"
