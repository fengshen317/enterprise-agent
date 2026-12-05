"""验证受控版本的并发发行、任务隔离和审批审计。"""

import asyncio
from collections import Counter
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.models.document_control import DocumentControlEvent
from app.models.identity import Workspace
from app.models.knowledge import KnowledgeBase, KnowledgeDocument
from app.schemas.auth import ResourceScope
from tests.auth_helpers import add_identity
from tests.test_knowledge_integration import FakeRagflow
from tests.test_knowledge_integration import knowledge_app as knowledge_app

pytestmark = pytest.mark.integration
API = "/api/document-control"


async def prepare_revisions(app: FastAPI, scope: ResourceScope) -> tuple[str, UUID, list[UUID]]:
    """构造三个同链、已准备好索引的物理版本，专测 PostgreSQL 中的工作流。"""
    kb_id = uuid4()
    doc_ids = [uuid4() for _ in range(3)]
    async with app.state.database.session_factory.begin() as session:
        slug = await session.scalar(select(Workspace.slug).where(Workspace.id == scope.workspace_id))
        assert slug
        session.add(KnowledgeBase(
            id=kb_id, workspace_id=scope.workspace_id, owner_user_id=scope.user_id, name="受控质量制度",
            status="ready", backend="native", control_kind="department", control_owner="质量部",
        ))
        await session.flush()
        for version, doc_id in enumerate(doc_ids, start=1):
            session.add(KnowledgeDocument(
                id=doc_id, kb_id=kb_id, workspace_id=scope.workspace_id, uploaded_by_user_id=scope.user_id,
                name="质量制度.txt", sha256="a" * 64, object_key=f"test/{doc_id}", active_run_id=uuid4(),
                status="ready", version_number=version, version_root_id=doc_ids[0] if version > 1 else None,
                is_current=False,
            ))
        return slug, kb_id, doc_ids


async def test_concurrent_release_preserves_review_audit(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow],
) -> None:
    """旧审批基线只允许一次发行，重复动作不增加审计或签收。"""
    app, admin, _ = knowledge_app
    scope: ResourceScope = app.state.test_scope
    slug, kb_id, (first, second, third) = await prepare_revisions(app, scope)
    versions = [f"{API}/documents/{doc_id}" for doc_id in (first, second, third)]
    workflow_url = f"{API}/libraries/{kb_id}/workflow"
    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="http://test") as reviewer,
        AsyncClient(transport=transport, base_url="http://test") as recipient,
    ):
        approver = await add_identity(app, reviewer, workspace=slug)
        reader = await add_identity(app, recipient, workspace=slug)
        submit = {"reviewer_id": str(approver.user_id)}
        audience = {"recipient_ids": [str(reader.user_id)]}
        first_url = versions[0]
        assert (await admin.post(f"{first_url}/submit", json={"reviewer_id": str(scope.user_id)})).status_code == 422
        assert (await admin.post(f"{first_url}/submit", json=submit)).status_code == 204
        assert (await admin.post(f"{first_url}/submit", json=submit)).status_code == 204
        assert (await recipient.get(workflow_url)).json() == {"revisions": [], "members": [], "issues": []}
        assert len((await reviewer.get(workflow_url)).json()["revisions"]) == 1
        assert (await recipient.post(f"{first_url}/decide", json={"decision": "approve"})).status_code == 404
        returned = {"decision": "return", "comment": "核对现行版本"}
        assert (await reviewer.post(f"{first_url}/decide", json=returned)).status_code == 204
        assert (await reviewer.post(f"{first_url}/decide", json=returned)).status_code == 204
        assert (await admin.post(f"{first_url}/submit", json=submit)).status_code == 204
        assert (await reviewer.post(f"{first_url}/decide", json={"decision": "approve"})).status_code == 204
        assert (await admin.post(f"{first_url}/release", json=audience)).status_code == 204
        assert (await admin.post(f"{first_url}/release", json=audience)).status_code == 204
        first_issue = (await recipient.get(f"{API}/inbox")).json()["receipts"][0]["issue_id"]
        assert (await reviewer.post(f"{API}/issues/{first_issue}/acknowledge", json={})).status_code == 404
        assert (await recipient.post(f"{API}/issues/{first_issue}/acknowledge", json={})).status_code == 204
        assert (await recipient.post(f"{API}/issues/{first_issue}/acknowledge", json={})).status_code == 204
        for version_url in versions[1:]:
            assert (await admin.post(f"{version_url}/submit", json=submit)).status_code == 204
            assert (await reviewer.post(f"{version_url}/decide", json={"decision": "approve"})).status_code == 204
        releases = await asyncio.gather(*(admin.post(f"{url}/release", json=audience) for url in versions[1:]))
        assert sorted(response.status_code for response in releases) == [204, 409]
        assert next(item for item in releases if item.status_code == 409).json()["error"]["code"] == (
            "DOCUMENT_VERSION_CONFLICT"
        )
        winning = (second, third)[0 if releases[0].status_code == 204 else 1]
        receipt_view = (await recipient.get(workflow_url)).json()["issues"]
        assert [item["document_id"] for item in receipt_view] == [str(winning)]
        assert (await recipient.post(f"{API}/issues/{first_issue}/acknowledge", json={})).status_code == 409
    async with app.state.database.session_factory() as session:
        current = await session.scalar(select(KnowledgeDocument.id).where(
            KnowledgeDocument.kb_id == kb_id, KnowledgeDocument.is_current.is_(True),
        ))
        assert current == winning
        events = list(await session.scalars(select(DocumentControlEvent).where(
            DocumentControlEvent.document_id.in_((first, second, third)),
        )))
        assert Counter(event.event_type for event in events) == {
            "submitted": 4, "approved": 3, "returned": 1, "released": 1, "replaced": 1, "acknowledged": 1,
        }
        returned_event = next(event for event in events if event.event_type == "returned")
        assert returned_event.actor_id == approver.user_id and returned_event.comment == "核对现行版本"
