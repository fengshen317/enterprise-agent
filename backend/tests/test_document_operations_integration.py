"""在隔离的 PostgreSQL 中模拟写入成功、浏览器丢失响应及同键并发。"""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update

from app.models.document_control import DocumentControlApprovalRun, DocumentControlIssue, DocumentControlReleaseSchedule
from app.models.knowledge import KnowledgeBase, KnowledgeDocument
from app.services.knowledge_native import NativeKnowledge
from tests.auth_helpers import add_identity
from tests.test_document_control_integration import API, prepare_revisions
from tests.test_knowledge_integration import FakeRagflow
from tests.test_knowledge_integration import knowledge_app as knowledge_app

pytestmark = pytest.mark.integration


async def test_commit_receipts_for_direct_release(knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow]) -> None:
    """两个并发提交只创建一轮；失败不留回执，预约重试不能替换已有预约。"""
    app, admin, _ = knowledge_app
    _, kb_id, (doc, other, _) = await prepare_revisions(app, app.state.test_scope)
    async with app.state.database.session_factory.begin() as session:
        await session.execute(
            update(KnowledgeBase)
            .where(KnowledgeBase.id == kb_id)
            .values(
                document_control_config={"publish_mode": "direct", "_version": 1, "allow_scheduled_release": True},
            )
        )
    endpoint = f"{API}/documents/{doc}"
    receipts = f"/api/knowledge-documents/{doc}/operations"
    submit, release, scheduled = uuid4(), uuid4(), uuid4()
    assert (
        await admin.post(f"{endpoint}/release", json={}, headers={"Idempotency-Key": str(release)})
    ).status_code == 409
    assert (await admin.get(f"{receipts}/{release}")).json()["operation"] is None
    submitted = await asyncio.gather(
        *(admin.post(f"{endpoint}/submit", json={}, headers={"Idempotency-Key": str(submit)}) for _ in range(2))
    )
    assert [row.status_code for row in submitted] == [204, 204]
    confirmation = (await admin.get(f"{receipts}/{submit}")).json()
    assert confirmation["operation"] == "submit"
    assert confirmation["write_request_id"] in {row.headers["X-Request-ID"] for row in submitted}
    conflict = await admin.post(f"{endpoint}/release", json={}, headers={"Idempotency-Key": str(submit)})
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "DOCUMENT_OPERATION_CONFLICT"
    schedule = {"scheduled_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat()}
    for _ in range(2):
        response = await admin.post(f"{endpoint}/release", json=schedule, headers={"Idempotency-Key": str(scheduled)})
        assert response.status_code == 204, response.text
    assert (await admin.get(f"{receipts}/{scheduled}")).json()["operation"] == "release"
    conflict = await admin.post(f"{endpoint}/release", json={}, headers={"Idempotency-Key": str(scheduled)})
    assert conflict.status_code == 409
    for _ in range(2):
        result = await admin.post(f"{endpoint}/release", json={}, headers={"Idempotency-Key": str(release)})
        assert result.status_code == 204
        assert result.headers["Server-Timing"].startswith("app;dur=")
    assert (await admin.get(f"{receipts}/{release}")).json()["operation"] == "release"
    assert (await admin.get(f"/api/knowledge-documents/{other}/operations/{release}")).json()["operation"] is None
    async with app.state.database.session_factory() as session:
        for model in (DocumentControlApprovalRun, DocumentControlReleaseSchedule, DocumentControlIssue):
            rows = await session.scalars(select(model).where(model.document_id == doc))
            assert len(rows.all()) == 1


async def test_parse_receipt_survives_worker_and_obeys_acl(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow],
) -> None:
    """已完成的解析在重放时不得再次入队；无权访问或其他用户不能读到回执。"""
    app, admin, _ = knowledge_app
    scope = app.state.test_scope
    slug, _, (doc, _, _) = await prepare_revisions(app, scope)
    factory = app.state.database.session_factory
    app.state.knowledge_service.native = NativeKnowledge(factory, app.state.knowledge_service.settings, None, None)
    path = f"/api/knowledge-documents/{doc}"
    operation = uuid4()
    headers = {"Idempotency-Key": str(operation)}
    check = f"{path}/operations/{operation}"
    assert (await admin.get(check)).json()["operation"] is None
    submitted = await admin.post(f"{path}/parse", json={}, headers=headers)
    assert submitted.status_code == 200 and submitted.json()["status"] == "uploaded", submitted.text
    async with factory.begin() as session:
        await session.execute(
            update(KnowledgeDocument)
            .where(KnowledgeDocument.id == doc)
            .values(
                status="ready",
                chunk_count=11,
                is_current=True,
                published_at=datetime.now(UTC),
            )
        )
    confirmed = await admin.get(check)
    assert confirmed.headers["cache-control"] == "no-store"
    assert confirmed.json()["operation"] == "parse" and confirmed.json()["document"]["chunk_count"] == 11
    assert confirmed.json()["write_request_id"] == submitted.headers["X-Request-ID"]
    replay = await admin.post(f"{path}/parse", json={}, headers=headers)
    assert replay.json()["status"] == "ready"
    assert (await admin.get(check)).json()["write_request_id"] == submitted.headers["X-Request-ID"]
    mismatch = await admin.post(f"{path}/parse", json={"basic_once": True}, headers=headers)
    assert mismatch.status_code == 409
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as reader:
        await add_identity(app, reader, workspace=slug)
        empty = (await reader.get(check)).json()
        assert empty["operation"] is None and empty["write_request_id"] is None
        assert (await reader.post(f"{path}/parse", json={}, headers=headers)).status_code == 403
        async with factory.begin() as session:
            await session.execute(update(KnowledgeDocument).where(KnowledgeDocument.id == doc).values(restricted=True))
        assert (await reader.get(check)).status_code == 404
