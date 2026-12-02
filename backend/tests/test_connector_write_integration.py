"""用真实运行、审批和账号绑定验证外部写工具，替换实际外部传输。"""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import delete

from app.connectors import ima, qq_mail_write
from app.connectors.base import ConnectorStatusInfo
from app.connectors.personal_cli import PersonalCliConnector
from app.models.approval import Approval
from app.models.connector import Connector
from app.models.tool_call import ToolCall
from app.schemas.chat import RunCreate
from app.services.approvals import ApprovalNotice
from app.services.personal_credentials import save_credentials
from app.services.tools import ToolExecutor
from tests.test_approvals_integration import wait_approval
from tests.test_chat_integration import ControlledProvider, new_conversation
from tests.test_chat_integration import chat as chat
from tests.test_tmeet_write import future_times, meeting_result


@pytest.mark.integration
@pytest.mark.parametrize("connector", ["tmeet", "qq_mail", "ima"])
async def test_bound_connector_writes_only_after_own_approval(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider],
    monkeypatch: pytest.MonkeyPatch,
    connector: str,
) -> None:
    """无绑定不装配，拒绝无外部动作，批准和重复提交只执行一次。"""
    app, client, _ = chat
    scope = app.state.test_scope
    factory = app.state.database.session_factory
    runtime = app.state.chat_runtime
    approvals = app.state.approval_service
    registry = app.state.connector_registry
    monkeypatch.setattr(runtime.settings, "connector_credential_key", SecretStr(Fernet.generate_key().decode()))
    notices: list[ApprovalNotice] = []

    async def capture_notice(notice: ApprovalNotice) -> None:
        """验证推送桥接得到的只是动作概要。"""
        notices.append(notice)

    approvals.on_requested.append(capture_notice)
    start, end = future_times()
    expected_writes = 1
    if connector == "tmeet":
        monkeypatch.setattr(
            PersonalCliConnector, "check_health", AsyncMock(return_value=ConnectorStatusInfo(status="connected")),
        )
        external: Mock = AsyncMock(return_value=meeting_result())
        monkeypatch.setattr(PersonalCliConnector, "_meeting_write_command", external)
        tool, risk = "tmeet__create_meeting", "write"
        params: dict[str, object] = {"subject": "审批中的私密文本", "start": start, "end": end}
        binding = {"profile_id": SecretStr(str(uuid4()))}
        field, expected_status = "subject", "created"
    elif connector == "qq_mail":
        external = Mock(return_value="<receipt@example.org>")
        monkeypatch.setattr(qq_mail_write, "_submit", external)
        tool, risk = "qq_mail__send_message", "external"
        params = {"to": ["recipient@example.org"], "subject": "测试回复", "body": "审批中的私密文本"}
        binding = {"email": SecretStr("tester@qq.com"), "auth_code": SecretStr("fixture-auth-code")}
        field, expected_status = "body", "accepted"
    else:
        external = Mock(side_effect=[({"note_id": "fixture-created"}, 200), ({"media_id": "receipt"}, 200)])

        async def request(
            namespace: str, action: str, body: dict[str, object], credentials: dict[str, str], *, write: bool = False,
        ) -> tuple[dict[str, object], int]:
            """通过官方接口形态模拟真实入库，避免连接正式账号。"""
            if write:
                return external(namespace, action, body, credentials)
            assert (namespace, action) == ("wiki", "get_addable_knowledge_base_list")
            return {"addable_knowledge_base_list": [{"id": "fixture-kb", "name": "项目知识库"}]}, 200

        monkeypatch.setattr(ima, "request", request)
        tool, risk = "ima__import_knowledge", "write"
        params = {
            "knowledge_base_id": "fixture-kb", "note": {"title": "纪要", "content": "审批中的私密文本"},
        }
        binding = {"client_id": SecretStr("fixture-client"), "api_key": SecretStr("fixture-auth-code")}
        field, expected_status = "content_md", "knowledge_imported"
        expected_writes = 2

    manage = f"/api/admin/connectors/{connector}"
    try:
        assert (await client.post(manage + "/install")).is_success
        assert (await client.post(manage + "/enabled", json={"enabled": True})).is_success
        assert tool not in (await runtime.assembler.assemble(scope, None)).tool_keys
        async with factory.begin() as session:
            await save_credentials(session, runtime.settings, scope, connector, binding)
        assembly = await runtime.assembler.assemble(scope, None)
        assert tool in assembly.tool_keys and tool not in assembly.for_child().tool_keys
        for decision in ("reject", "approve"):
            snapshot = await runtime.create_run(
                UUID(await new_conversation(client)),
                RunCreate(content="执行测试操作", idempotency_key=decision), scope,
            )
            await runtime.store.begin_run(snapshot.run.id)
            executor = ToolExecutor(
                factory, runtime.settings, snapshot.run.id,
                assembly=await runtime.assembler.assemble_for_run(snapshot.run.id), approval_service=approvals,
            )
            task = asyncio.create_task(executor.invoke(tool, params))
            try:
                approval = await wait_approval(client, snapshot.run.id)
                assert approval["risk_level"] == risk
                assert approval["args_preview"][field] == "审批中的私密文本"
                assert external.call_count == 0
                path = f"/api/runs/{snapshot.run.id}/approvals/{approval['id']}/decide"
                assert (await client.post(path, json={"decision": decision})).is_success
                result = json.loads(await asyncio.wait_for(task, 5))
                if decision == "reject":
                    assert result["error_code"] == "APPROVAL_REJECTED"
                    assert external.call_count == 0
                else:
                    assert result["ok"] and result["data"]["status"] == expected_status
                    await client.post(path, json={"decision": decision})
                    assert external.call_count == expected_writes
                    if connector == "ima":
                        assert [item.args[1] for item in external.call_args_list] == ["import_doc", "add_knowledge"]
                        assert external.call_args.args[2]["note_info"] == {"content_id": "fixture-created"}
                    trace = await client.get(f"/api/runs/{snapshot.run.id}/tool-calls")
                    assert trace.is_success and json.loads(trace.json()[0]["result"])["status"] == expected_status
                    assert "审批中的私密文本" not in trace.text and "fixture-auth-code" not in trace.text
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        assert len(notices) == 2
        assert all("审批中的私密文本" not in item.preview and "@" not in item.preview for item in notices)
    finally:
        async with factory.begin() as session:
            await session.execute(delete(Connector).where(Connector.key == connector))
        await registry.refresh(connector)


@pytest.mark.integration
@pytest.mark.parametrize("received", [False, True])
async def test_restart_preserves_or_flags_approved_connector_outcome(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider], received: bool,
) -> None:
    """已落盘的外部回执可保留，未确认的外部操作不恢复提交。"""
    app, client, _ = chat
    scope = app.state.test_scope
    factory = app.state.database.session_factory
    runtime = app.state.chat_runtime
    snapshot = await runtime.create_run(
        UUID(await new_conversation(client)), RunCreate(content="发送测试邮件", idempotency_key="restart"), scope,
    )
    run_id = snapshot.run.id
    await runtime.store.begin_run(run_id)
    now = datetime.now(UTC)
    tool = "qq_mail__send_message"
    async with factory.begin() as session:
        call = ToolCall(
            run_id=run_id, tool_name=tool, approval_required=True, risk_level="external",
            status="completed" if received else "awaiting_approval",
            result='{"status":"accepted"}' if received else None, finished_at=now if received else None,
        )
        session.add(call)
        await session.flush()
        session.add(Approval(
            workspace_id=scope.workspace_id, run_id=run_id, tool_call_id=call.id, tool_name=tool,
            tool_version=1, risk_level="external", args_digest="a" * 64, requested_by_user_id=scope.user_id,
            status="approved", expires_at=now + timedelta(minutes=1),
        ))

    await runtime.store.recover()
    run = (await client.get(f"/api/runs/{run_id}")).json()["run"]
    assert run["error_code"] == "PROCESS_RESTARTED" and "核对已批准的外部操作" in run["error_message"]
    audit = (await client.get(f"/api/runs/{run_id}/tool-calls")).json()[0]
    approval = (await client.get(f"/api/runs/{run_id}/approvals")).json()[0]
    if received:
        assert audit["status"] == "completed" and json.loads(audit["result"])["status"] == "accepted"
        assert approval["status"] == "executed"
    else:
        assert audit["status"] == "failed" and audit["error_code"] == "CONNECTOR_OUTCOME_UNKNOWN"
        assert approval["status"] == "failed"
