"""用独立测试库验证浏览器读数只能在授权任务范围内分析。"""

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select

from app.capabilities.builtins.reporting import report_specs
from app.core.errors import ApplicationError
from app.models.browser import BrowserRecord
from app.models.conversation import ChatReport, Message, Run
from app.schemas.auth import ResourceScope
from app.schemas.chat import RunCreate
from app.services.report_store import load_inputs, report_refs, source_inventory
from tests.test_chat_integration import ControlledProvider, new_conversation
from tests.test_chat_integration import chat as chat
from tests.test_reports_integration import REPORT, _executor

pytestmark = pytest.mark.integration
TABLE = {"columns": ["车间", "合格数"], "rows": [["一车间", "7"], ["二车间", "9"]], "truncated": True}
URL = "https://example.test/quality"


def _record(scope: ResourceScope, run: Run, **overrides: object) -> BrowserRecord:
    """构造一条带有表格、查询控件以及需剔除的 URL 参数的已落库结果。"""
    return BrowserRecord(
        id=uuid4(),
        workspace_id=scope.workspace_id,
        user_id=scope.user_id,
        kind="task",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        payload={
            "operation": "workflow",
            "status": "completed",
            "run_id": str(run.id),
            "conversation_id": str(run.conversation_id),
            "action": {"value": "private-control-input"},
            "result": {
                "url": URL + "?token=private-query#private-fragment",
                "title": "报表页",
                "controls": [{"value": "private-control-value"}],
                "tables": [TABLE],
            },
            **overrides,
        },
    )


async def test_authorized_browser_read_reaches_reporting_tool(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider], monkeypatch: pytest.MonkeyPatch
) -> None:
    """当前与前序步骤的读数能挂载到沙箱，工具只收到表格和脱敏来源。"""
    app, client, _ = chat
    runtime = app.state.chat_runtime
    factory = app.state.database.session_factory
    scope = app.state.test_scope
    for spec in report_specs(runtime.settings):
        if runtime.registry.resolve(spec.key) is None:
            runtime.registry.register(spec)

    taken: list[dict[str, bytes]] = []

    async def sandbox(*, files: dict[str, bytes], **kwargs: object) -> object:
        """记录现有沙箱入口实际收到的文件内容。"""
        taken.append(files)
        return REPORT

    monkeypatch.setattr("app.capabilities.builtins.reporting.run_report_sandbox", sandbox)
    conversation = UUID(await new_conversation(client))
    first = await runtime.create_run(conversation, RunCreate(content="取数", idempotency_key="browser-source"), scope)
    await runtime.store.begin_run(first.run.id)
    async with factory.begin() as session:
        read_run = await session.get_one(Run, first.run.id)
        read_run.work_id = read_run.id
        browser = _record(scope, read_run)
        session.add(browser)

    try:
        executor = await _executor(app, first.run.id)
        inventory = json.loads(await executor.invoke("inspect_analysis_data", {}))["data"]
        assert inventory["browser_sources"] == [
            {"id": str(browser.id), "name": f"浏览器表格（{URL}）", "format": "json",
             "tables": [{"columns": TABLE["columns"], "rows_read": 2, "truncated": True}]},
        ]
        await runtime.store.finish(first.run.id, "读数完成", "completed")
        followup = await runtime.create_run(
            conversation, RunCreate(content="计算日报", idempotency_key="browser-source-report"), scope
        )
        async with factory.begin() as session:
            report_run = await session.get_one(Run, followup.run.id)
            report_run.work_id = first.run.id

        await runtime.store.begin_run(followup.run.id)
        executor = await _executor(app, followup.run.id)
        analyzed = json.loads(await executor.invoke(
            "run_python_analysis", {"source_ids": [str(browser.id)], "code": "print('日报结果')"}
        ))
        assert analyzed["ok"], analyzed
        assert list(taken[0]) == ["input_1.json"]
        assert json.loads(taken[0]["input_1.json"]) == {
            "source": {"id": str(browser.id), "url": URL}, "tables": [TABLE],
        }
        await runtime.store.finish(followup.run.id, "日报完成", "completed")
    finally:
        async with factory.begin() as session:
            await session.execute(delete(BrowserRecord).where(BrowserRecord.id == browser.id))


async def test_browser_source_rejects_other_work_future_unauthorized_and_expired_records(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider],
) -> None:
    """目录和指定 ID 读取都校验任务、步骤顺序、用户、空间以及有效期。"""
    app, client, _ = chat
    runtime = app.state.chat_runtime
    scope = app.state.test_scope
    conversation = UUID(await new_conversation(client))
    earlier = await runtime.create_run(conversation, RunCreate(content="前一任务", idempotency_key="earlier"), scope)
    await runtime.store.begin_run(earlier.run.id)
    await runtime.store.finish(earlier.run.id, "前一任务结束", "completed")
    current = await runtime.create_run(conversation, RunCreate(content="当前任务", idempotency_key="current"), scope)
    async with app.state.database.session_factory() as session:
        first = await session.get_one(Run, earlier.run.id)
        first.work_id = first.id
        run = await session.get_one(Run, current.run.id)
        run.work_id = run.id
        future = Run(
            id=uuid4(), conversation_id=conversation, work_id=run.id, idempotency_key="future", model=run.model,
            input_sequence=run.input_sequence, status="completed", finished_at=datetime.now(UTC),
        )
        session.add(future)
        await session.flush()
        session.add(Message(conversation_id=conversation, run_id=future.id, sequence=run.input_sequence + 2,
                            role="assistant", status="completed", content="后一尝试的步骤"))
        workflow = str(uuid4())
        foreign, later = _record(scope, first), _record(scope, future, workflow_id=workflow, data_epoch=2)
        expired = _record(scope, run)
        stale = _record(scope, run, workflow_id=workflow)
        page_one = _record(scope, run, workflow_id=workflow, data_epoch=1)
        page_two = _record(scope, run, workflow_id=workflow, data_epoch=1)
        expired.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        form_preview = _record(scope, run, operation="fill_preview")
        pending = _record(scope, run, status="waiting_device")
        mismatched_conversation = _record(scope, run, conversation_id=str(uuid4()))
        unconfirmed = _record(scope, run, result={"url": URL, "tables": [TABLE], "step_issue": "action_unconfirmed"})
        blocked = [foreign, later, expired, stale, form_preview, pending, mismatched_conversation, unconfirmed]
        session.add_all([*blocked, page_one, page_two])
        await session.flush()

        inventory = await source_inventory(session, scope, run)
        entries = inventory["browser_sources"]
        assert isinstance(entries, list)
        assert {entry["id"] for entry in entries} == {str(page_one.id), str(page_two.id)}
        for unavailable in blocked:
            with pytest.raises(ApplicationError, match="未找到此对话中的报表"):
                await load_inputs(session, scope, run, [unavailable.id])
        for wrong_scope in (ResourceScope(uuid4(), scope.workspace_id), ResourceScope(scope.user_id, uuid4())):
            assert (await source_inventory(session, wrong_scope, run))["browser_sources"] == []
            with pytest.raises(ApplicationError, match="未找到此对话中的报表"):
                await load_inputs(session, wrong_scope, run, [page_one.id])

        # 成功改了查询条件但暂未读取表格时，前一组分页也应停止用于日报。
        session.add(_record(scope, run, workflow_id=workflow, data_epoch=2, result={"url": URL, "tables": []}))
        await session.flush()
        assert (await source_inventory(session, scope, run))["browser_sources"] == []
        with pytest.raises(ApplicationError, match="未找到此对话中的报表"):
            await load_inputs(session, scope, run, [page_two.id])


async def test_resumed_reply_refs_reuse_only_previous_report_for_same_work(
    chat: tuple[FastAPI, httpx.AsyncClient, ControlledProvider],
) -> None:
    """恢复回复展示已经落库的报表，指针无法借用其它任务的报表。"""
    app, client, _ = chat
    runtime = app.state.chat_runtime
    scope = app.state.test_scope
    conversation = UUID(await new_conversation(client))
    original = await runtime.create_run(
        conversation, RunCreate(content="原任务", idempotency_key="report-original"), scope
    )
    await runtime.store.begin_run(original.run.id)
    await runtime.store.finish(original.run.id, "日报已保存，生成说明失败", "failed")
    continuation = await runtime.create_run(
        conversation, RunCreate(content="继续任务", idempotency_key="report-resumed"), scope
    )
    async with app.state.database.session_factory() as session:
        failed = await session.get_one(Run, original.run.id)
        resumed = await session.get_one(Run, continuation.run.id)
        old_reply = (await session.scalars(select(Message).where(Message.run_id == failed.id))).one()
        new_reply = (await session.scalars(select(Message).where(Message.run_id == resumed.id))).one()
        identifier = uuid4()
        failed.work_id = failed.id
        resumed.work_id = failed.id
        resumed.clarification_context = {"work_report_id": str(identifier)}
        session.add(ChatReport(
            id=identifier, message_id=old_reply.id, title="质量日报", data=REPORT, source_files=[], code="计算脚本",
        ))
        await session.flush()

        linked = await report_refs(session, [old_reply.id, new_reply.id])
        assert [ref.id for ref in linked[old_reply.id]] == [identifier]
        assert [ref.id for ref in linked[new_reply.id]] == [identifier]
        resumed.work_id = resumed.id
        await session.flush()
        assert await report_refs(session, [new_reply.id]) == {}
