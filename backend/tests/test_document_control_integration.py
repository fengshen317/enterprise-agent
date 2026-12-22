"""验证受控版本的并发发行、任务隔离和审批审计。"""

import asyncio
from collections import Counter
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.document_control import DocumentControlEvent
from app.models.identity import Workspace
from app.models.knowledge import KnowledgeBase, KnowledgeDocument, KnowledgeDocumentGrant, KnowledgePermissionAudit
from app.schemas.auth import ResourceScope
from app.schemas.knowledge import KnowledgeChunk, KnowledgeSearchArgs, KnowledgeSearchResult
from app.services.knowledge import KnowledgeService
from tests.auth_helpers import add_identity
from tests.test_knowledge_integration import FakeRagflow
from tests.test_knowledge_integration import knowledge_app as knowledge_app

pytestmark = pytest.mark.integration
API = "/api/document-control"


async def prepare_revisions(
    app: FastAPI, scope: ResourceScope, *, name: str = "受控质量制度",
) -> tuple[str, UUID, list[UUID]]:
    """构造三个同链、已准备好索引的物理版本，专测 PostgreSQL 中的工作流。"""
    kb_id = uuid4()
    doc_ids = [uuid4() for _ in range(3)]
    async with app.state.database.session_factory.begin() as session:
        slug = await session.scalar(select(Workspace.slug).where(Workspace.id == scope.workspace_id))
        assert slug
        session.add(KnowledgeBase(
            id=kb_id, workspace_id=scope.workspace_id, owner_user_id=scope.user_id, name=name,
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


async def test_direct_submit_without_reviewer(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow],
) -> None:
    """直接发布没有审批人，也必须能冻结原件并进入待发布。"""
    app, admin, _ = knowledge_app
    _, kb_id, documents = await prepare_revisions(app, app.state.test_scope)
    async with app.state.database.session_factory.begin() as session:
        await session.execute(
            update(KnowledgeBase).where(KnowledgeBase.id == kb_id).values(
                document_control_config={"publish_mode": "direct", "_version": 1}
            )
        )
    response = await admin.post(f"{API}/documents/{documents[0]}/submit", json={"reviewer_id": None})
    assert response.status_code == 204, response.text
    flow = await admin.get(f"{API}/libraries/{kb_id}/workflow")
    assert flow.status_code == 200, flow.text
    assert flow.json()["settings_version"] == 1
    assert any(item["status"] == "approved" for item in flow.json()["revisions"])
    released = await admin.post(f"{API}/documents/{documents[0]}/release", json={"recipient_ids": []})
    assert released.status_code == 204, released.text


async def test_reviewer_progress_without_candidates(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow],
) -> None:
    """仅有审批权的用户能看到自己的有效待办，但不能列举其他候选人。"""
    app, admin, _ = knowledge_app
    slug, kb_id, documents = await prepare_revisions(app, app.state.test_scope)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as reviewer:
        approver = await add_identity(app, reviewer, workspace=slug)
        response = await admin.post(
            f"{API}/documents/{documents[0]}/submit", json={"reviewer_id": str(approver.user_id)},
        )
        assert response.status_code == 204
        flow = (await reviewer.get(f"{API}/libraries/{kb_id}/workflow")).json()
        assert flow.get("reviewers", []) == []
        node = flow["revisions"][0]["approval_nodes"][0]
        assert node["status"] == "current"
        assert node["tasks"][0]["eligible"]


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
        assert (await recipient.get(workflow_url)).json() == {
            "revisions": [], "members": [], "reviewers": [], "issues": [],
            "settings": None, "settings_version": 0,
        }
        assert len((await reviewer.get(workflow_url)).json()["revisions"]) == 1
        timeline = f"{API}/libraries/{kb_id}/timeline/{first}"
        assert (await recipient.get(timeline)).status_code == 404
        assert [row["event_type"] for row in (await reviewer.get(timeline)).json()] == ["submitted"]
        assert (await recipient.post(f"{first_url}/decide", json={"decision": "approve"})).status_code == 404
        returned = {"decision": "return", "comment": "核对现行版本"}
        assert (await reviewer.post(f"{first_url}/decide", json=returned)).status_code == 204
        assert (await reviewer.post(f"{first_url}/decide", json=returned)).status_code == 204
        assert (await admin.post(f"{first_url}/submit", json=submit)).status_code == 204
        assert (await reviewer.post(f"{first_url}/decide", json={"decision": "approve"})).status_code == 204
        assert (await reviewer.get(timeline)).status_code == 404
        history = (await admin.get(timeline)).json()
        assert [row["event_type"] for row in history] == ["approved", "submitted", "returned", "submitted"]
        assert history[2]["comment"] == "核对现行版本"
        assert all(row["actor_name"] and row["document_id"] == str(first) for row in history)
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
        assert all(event.candidate_sha256 == "a" * 64 for event in events)
        returned_event = next(event for event in events if event.event_type == "returned")
        assert returned_event.actor_id == approver.user_id and returned_event.comment == "核对现行版本"


async def test_failed_parsing_keeps_document_control_and_manager_log(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow],
) -> None:
    """原件已保存时解析失败不应阻断送审、批准和发布，普通读者不可读管理日志。"""
    app, admin, _ = knowledge_app
    scope: ResourceScope = app.state.test_scope
    slug, kb_id, (document_id, _, _) = await prepare_revisions(app, scope)
    async with app.state.database.session_factory.begin() as session:
        await session.execute(update(KnowledgeDocument).where(KnowledgeDocument.id == document_id).values(
            status="failed", error_code="PARSER_FAILED", active_run_id=None,
        ))
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as reviewer:
        reviewer_scope = await add_identity(app, reviewer, workspace=slug)
        version = f"{API}/documents/{document_id}"
        submitted = await admin.post(f"{version}/submit", json={"reviewer_id": str(reviewer_scope.user_id)})
        assert submitted.status_code == 204
        assert (await reviewer.post(f"{version}/decide", json={"decision": "approve"})).status_code == 204
        assert (await admin.post(f"{version}/release", json={
            "recipient_ids": [str(reviewer_scope.user_id)],
        })).status_code == 204
        events = (await admin.get(f"{API}/libraries/{kb_id}/events")).json()
        assert [row["event_type"] for row in events] == ["released", "approved", "submitted"]
        assert (await reviewer.get(f"{API}/libraries/{kb_id}/events")).status_code == 403
    async with app.state.database.session_factory() as session:
        released = await session.get(KnowledgeDocument, document_id)
        assert released and released.is_current and released.status == "failed" and released.active_run_id is None


async def test_controlled_folders_keep_versions_together_and_reject_cross_library_parent(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow],
) -> None:
    """目录归属持久化且不会凭目录 ID 跨库移动文件。"""
    app, admin, _ = knowledge_app
    scope: ResourceScope = app.state.test_scope
    _, kb_id, (first, second, _) = await prepare_revisions(app, scope)
    _, other_id, _ = await prepare_revisions(app, scope, name="其他受控质量制度")
    root = (await admin.post(f"/api/knowledge-bases/{kb_id}/folders", json={
        "name": "制度", "parent_id": None,
    })).json()
    child = (await admin.post(f"/api/knowledge-bases/{kb_id}/folders", json={
        "name": "审核中", "parent_id": root["id"],
    })).json()
    assert {row["name"] for row in (await admin.get(f"/api/knowledge-bases/{kb_id}/folders")).json()} == {
        "审核中", "制度",
    }
    assert (await admin.post(f"/api/knowledge-bases/{other_id}/folders", json={
        "name": "越界", "parent_id": root["id"],
    })).status_code == 404
    moved = await admin.patch(f"/api/knowledge-documents/{first}/folder", json={"folder_id": child["id"]})
    assert moved.status_code == 200 and moved.json()["folder_id"] == child["id"]
    async with app.state.database.session_factory() as session:
        versions = list(await session.scalars(select(KnowledgeDocument).where(
            KnowledgeDocument.id.in_((first, second)),
        )))
        assert {doc.folder_id for doc in versions} == {UUID(child["id"])}
    assert (await admin.delete(f"/api/knowledge-bases/{kb_id}/folders/{child['id']}")).status_code == 409


async def test_approval_rejects_changed_candidate_digest(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow],
) -> None:
    """核对送审后的原件指纹变化不会继续批准、发布或重提同一版本。"""
    app, admin, _ = knowledge_app
    scope: ResourceScope = app.state.test_scope
    slug, kb_id, (first, _, _) = await prepare_revisions(app, scope)
    version = f"{API}/documents/{first}"
    transport = ASGITransport(app=app)

    async def replace_digest(digest: str) -> None:
        """模拟版本记录与审批快照失去一致性。"""
        async with app.state.database.session_factory.begin() as session:
            await session.execute(update(KnowledgeDocument).where(KnowledgeDocument.id == first).values(sha256=digest))

    async with AsyncClient(transport=transport, base_url="http://test") as reviewer:
        reviewer_scope = await add_identity(app, reviewer, workspace=slug)
        reviewer_body = {"reviewer_id": str(reviewer_scope.user_id)}
        approval = {"decision": "approve"}
        audience = {"recipient_ids": [str(reviewer_scope.user_id)]}
        assert (await admin.post(f"{version}/submit", json=reviewer_body)).status_code == 204
        await replace_digest("b" * 64)
        for blocked in (
            await admin.post(f"{version}/submit", json=reviewer_body),
            await reviewer.post(f"{version}/decide", json=approval),
        ):
            assert blocked.status_code == 409
            assert blocked.json()["error"]["code"] == "DOCUMENT_CONTROL_SNAPSHOT_MISMATCH"
        await replace_digest("a" * 64)
        assert (await reviewer.post(f"{version}/decide", json=approval)).status_code == 204
        await replace_digest("b" * 64)
        release = await admin.post(f"{version}/release", json=audience)
        assert release.status_code == 409
        assert release.json()["error"]["code"] == "DOCUMENT_CONTROL_SNAPSHOT_MISMATCH"
        workflow = (await admin.get(f"{API}/libraries/{kb_id}/workflow")).json()
        assert workflow["issues"] == []
        assert next(item for item in workflow["revisions"] if item["document_id"] == str(first))["status"] == "approved"


async def test_reassign_pending_review_after_file_access_changes(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow],
) -> None:
    """从文件白名单撤掉审批人后可改派，原审批人不能查询或审批该稿。"""
    app, admin, _ = knowledge_app
    scope: ResourceScope = app.state.test_scope
    slug, kb_id, (first, _, _) = await prepare_revisions(app, scope)
    transport = ASGITransport(app=app)
    workflow_url = f"{API}/libraries/{kb_id}/workflow"
    versions = f"{API}/documents/{first}"
    readers_url = f"/api/knowledge-documents/{first}/readers"
    async with (
        AsyncClient(transport=transport, base_url="http://test") as contributor,
        AsyncClient(transport=transport, base_url="http://test") as previous_reviewer,
        AsyncClient(transport=transport, base_url="http://test") as next_reviewer,
    ):
        writer = await add_identity(app, contributor, workspace=slug)
        previous = await add_identity(app, previous_reviewer, workspace=slug)
        replacement = await add_identity(app, next_reviewer, workspace=slug)
        policy = await admin.patch(f"/api/knowledge-bases/{kb_id}/permissions", json={
            "revision": 0, "visibility": "restricted", "grants": [
                {"subject_type": "user", "subject_id": str(user_id), "roles": roles}
                for user_id, roles in [(scope.user_id, ["manager", "publisher"]), (writer.user_id, ["contributor"]),
                                       (previous.user_id, ["reviewer"]), (replacement.user_id, ["reviewer"])]
            ],
        })
        assert policy.status_code == 200, policy.text
        members = await contributor.get(f"/api/knowledge-bases/{kb_id}/access-members")
        assert members.status_code == 200, members.text
        assert {item["id"] for item in members.json()} == {
            str(user_id) for user_id in (scope.user_id, writer.user_id, previous.user_id, replacement.user_id)
        }
        allowed = [scope.user_id, writer.user_id, previous.user_id, replacement.user_id]
        async with app.state.database.session_factory.begin() as session:
            doc = await session.get(KnowledgeDocument, first)
            assert doc is not None
            doc.restricted = True
            doc.uploaded_by_user_id = writer.user_id
            session.add_all(KnowledgeDocumentGrant(document_id=first, workspace_id=scope.workspace_id, user_id=user_id)
                            for user_id in allowed)
        pending = await contributor.post(f"{versions}/submit", json={"reviewer_id": str(previous.user_id)})
        assert pending.status_code == 204
        premature = await contributor.post(f"{versions}/submit", json={"reviewer_id": str(replacement.user_id)})
        assert premature.status_code == 409
        readers = {"user_ids": [str(user_id) for user_id in allowed if user_id != previous.user_id]}
        assert (await contributor.post(readers_url, json=readers)).status_code == 403
        assert (await admin.post(readers_url, json=readers)).status_code == 200
        before = (await contributor.get(workflow_url)).json()["revisions"]
        review = next(item for item in before if item["document_id"] == str(first))
        assert review["status"] == "review" and not review["can_reassign"]
        assert review["approval_nodes"][0]["status"] == "needs_reassignment"
        assert str(previous.user_id) in review["ineligible_reviewer_ids"]
        assert (await previous_reviewer.get(f"{API}/inbox")).json()["reviews"] == []
        assert (await previous_reviewer.post(f"{versions}/decide", json={"decision": "approve"})).status_code == 404
        manager_view = (await admin.get(workflow_url)).json()["revisions"]
        pending_view = next(item for item in manager_view if item["document_id"] == str(first))
        assert pending_view["can_reassign"]
        task_id = pending_view["approval_nodes"][0]["tasks"][0]["task_id"]
        target = f"{versions}/tasks/{task_id}/reassign"
        payload = {
            "assignee_id": str(replacement.user_id),
            "reason": "原审批人已无文件读取权",
            "expected_state_version": pending_view["state_version"],
        }
        assert (await contributor.post(target, json=payload)).status_code == 403
        changed = await admin.post(target, json=payload)
        assert changed.status_code == 204, changed.text
        updated = (await contributor.get(workflow_url)).json()["revisions"]
        review = next(item for item in updated if item["document_id"] == str(first))
        assert review["reviewer_id"] == str(replacement.user_id) and not review["can_reassign"]
        assert review["current_assignees"][0]["user_id"] == str(replacement.user_id)
        assert (await next_reviewer.post(f"{versions}/decide", json={"decision": "approve"})).status_code == 204
        release = await admin.post(f"{versions}/release", json={"recipient_ids": [str(writer.user_id)]})
        assert release.status_code == 204
    async with app.state.database.session_factory() as session:
        submissions = list(await session.scalars(select(DocumentControlEvent).where(
            DocumentControlEvent.document_id == first, DocumentControlEvent.event_type.in_(("submitted", "reassigned")),
        ).order_by(DocumentControlEvent.occurred_at)))
        assert [event.reviewer_id for event in submissions] == [previous.user_id, replacement.user_id]
        assert all(event.candidate_sha256 == "a" * 64 for event in submissions)


async def test_narrow_reads_for_a_shared_document_version_chain(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """收窄已有文件时覆盖全版本，复核已读到旧元数据的并发请求。"""
    app, admin, _ = knowledge_app
    service: KnowledgeService = app.state.knowledge_service
    owner: ResourceScope = app.state.test_scope
    slug, kb_id, (first, second, third) = await prepare_revisions(app, owner)
    transport = ASGITransport(app=app)
    base = f"/api/knowledge-bases/{kb_id}"
    original = f"/api/knowledge-documents/{first}"
    current = f"/api/knowledge-documents/{second}"
    async with (
        AsyncClient(transport=transport, base_url="http://test") as reader,
        AsyncClient(transport=transport, base_url="http://test") as colleague,
    ):
        denied = await add_identity(app, reader, workspace=slug)
        allowed = await add_identity(app, colleague, workspace=slug)
        role_grants = [(owner.user_id, ["manager", "contributor", "publisher"]), (denied.user_id, ["history"]),
                       (allowed.user_id, ["history", "reviewer"])]
        policy = await admin.patch(f"{base}/permissions", json={
            "revision": 0, "visibility": "workspace", "grants": [
                {"subject_type": "user", "subject_id": str(user_id), "roles": roles}
                for user_id, roles in role_grants
            ],
        })
        assert policy.status_code == 200, policy.text
        for version_id in (first, second):
            workflow = f"{API}/documents/{version_id}"
            submission = await admin.post(f"{workflow}/submit", json={"reviewer_id": str(allowed.user_id)})
            assert submission.status_code == 204
            assert (await colleague.post(f"{workflow}/decide", json={"decision": "approve"})).status_code == 204
            release = await admin.post(f"{workflow}/release", json={"recipient_ids": [str(allowed.user_id)]})
            assert release.status_code == 204
        assert (await reader.get(original)).status_code == 200
        assert (await reader.get(f"{current}/chunks")).status_code == 200
        assert (await admin.get(f"{current}/readers")).json() == {"user_ids": []}
        allowed_ids = [str(owner.user_id), str(allowed.user_id)]
        body = {"user_ids": allowed_ids}
        assert (await reader.post(f"{current}/readers", json=body)).status_code == 403

        load_document = service._document
        narrowed = False

        async def load_before_narrowing(
            session: AsyncSession, scope: ResourceScope, document_id: UUID,
        ) -> KnowledgeDocument:
            """在普通读者查出旧行后，提交另一个请求的权限变更。"""
            nonlocal narrowed
            document = await load_document(session, scope, document_id)
            if scope == denied and not narrowed:
                assert document.restricted is False
                response = await admin.post(f"{current}/readers", json=body)
                assert response.status_code == 200, response.text
                narrowed = True
            return document

        monkeypatch.setattr(service, "_document", load_before_narrowing)
        assert (await reader.get(current)).status_code == 404
        assert narrowed
        assert (await reader.get(original)).status_code == 404
        assert (await reader.get(f"{current}/chunks")).status_code == 404
        assert (await reader.get(f"{current}/version-diff?against={first}")).status_code == 404
        assert (await reader.get(f"{base}/documents")).json() == []
        assert (await colleague.get(current)).json()["restricted"] is True
        assert (await colleague.get(original)).json()["restricted"] is True
        assert (await colleague.get(f"{current}/chunks")).status_code == 200
        assert set((await admin.get(f"{original}/readers")).json()["user_ids"]) == set(allowed_ids)
        assert (await admin.get(f"/api/knowledge-documents/{third}")).json()["restricted"] is True
        assert (await admin.post(f"{original}/readers", json=body)).status_code == 200
    async with service.factory() as session:
        audits = list(await session.scalars(select(KnowledgePermissionAudit).where(
            KnowledgePermissionAudit.target_id == first, KnowledgePermissionAudit.action == "readers_updated",
        )))
        assert len(audits) == 1
        assert audits[0].details["restricted_before"] is False
        assert set(audits[0].details["readers"]) == set(allowed_ids)


async def test_group_scope_and_separate_control_roles(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow],
) -> None:
    """校验目录、审核、发布、只读分块和组撤权的授权一致性。"""
    app, admin, _ = knowledge_app
    scope: ResourceScope = app.state.test_scope
    slug, kb_id, (first, _, _) = await prepare_revisions(app, scope)
    transport = ASGITransport(app=app)
    base = f"/api/knowledge-bases/{kb_id}"
    draft = f"{API}/documents/{first}"
    async with (
        AsyncClient(transport=transport, base_url="http://test") as contributor,
        AsyncClient(transport=transport, base_url="http://test") as reviewer,
        AsyncClient(transport=transport, base_url="http://test") as publisher,
        AsyncClient(transport=transport, base_url="http://test") as reader,
    ):
        contributor_scope = await add_identity(app, contributor, workspace=slug)
        reviewer_scope = await add_identity(app, reviewer, workspace=slug)
        publisher_scope = await add_identity(app, publisher, workspace=slug)
        reader_scope = await add_identity(app, reader, workspace=slug)
        group_url = "/api/knowledge-permission-groups"
        group_body = {"name": "质量读者组", "kind": "department", "member_ids": [str(reader_scope.user_id)]}
        group_result = await admin.post(group_url, json=group_body)
        assert group_result.status_code == 201, group_result.text
        group_id = group_result.json()["id"]
        assert (await contributor.post(group_url, json=group_body)).status_code == 403
        reviewer_group = await admin.post(group_url, json={
            "name": "质量审批组", "kind": "department", "member_ids": [str(reviewer_scope.user_id)],
        })
        assert reviewer_group.status_code == 201, reviewer_group.text
        policy = {"visibility": "restricted", "revision": 0, "grants": [
            {"subject_type": "user", "subject_id": str(contributor_scope.user_id), "roles": ["contributor"]},
            {"subject_type": "group", "subject_id": reviewer_group.json()["id"], "roles": ["reviewer"]},
            {"subject_type": "user", "subject_id": str(publisher_scope.user_id), "roles": ["publisher"]},
            {"subject_type": "group", "subject_id": group_id, "roles": ["reader"]},
        ]}
        result = await admin.patch(f"{base}/permissions", json=policy)
        assert result.status_code == 200, result.text
        assert result.json()["revision"] == 1
        assert (await admin.patch(f"{base}/permissions", json=policy)).status_code == 409
        assert (await reader.get(base)).json()["capabilities"] == ["read"]
        assert (await contributor.get(base)).json()["capabilities"] == ["contribute", "read"]
        assert (await contributor.get(f"{base}/permissions")).status_code == 403
        assert (await admin.get(base)).json()["capabilities"] == ["manage", "read"]

        async with app.state.database.session_factory.begin() as session:
            doc = await session.get(KnowledgeDocument, first)
            assert doc is not None
            doc.uploaded_by_user_id = contributor_scope.user_id
        workflow = await contributor.get(f"{API}/libraries/{kb_id}/workflow")
        assert workflow.status_code == 200, workflow.text
        assert [candidate["user_id"] for candidate in workflow.json()["reviewers"]] == [str(reviewer_scope.user_id)]
        submit = {"reviewer_id": str(reviewer_scope.user_id)}
        assert (await reader.get(f"/api/knowledge-documents/{first}")).status_code == 404
        rejected = await contributor.post(f"{draft}/submit", json={"reviewer_id": str(reader_scope.user_id)})
        assert rejected.status_code == 422
        submit_result = await contributor.post(f"{draft}/submit", json=submit)
        assert submit_result.status_code == 204, submit_result.text
        assert (await reviewer.get(f"/api/knowledge-documents/{first}")).status_code == 200
        assert (await reviewer.post(f"{draft}/decide", json={"decision": "approve"})).status_code == 204
        release = {"recipient_ids": [str(reader_scope.user_id)]}
        assert (await contributor.post(f"{draft}/release", json=release)).status_code == 403
        assert (await publisher.post(f"{draft}/release", json=release)).status_code == 204
        assert (await reader.get(f"/api/knowledge-documents/{first}/chunks")).status_code == 200
        assert (await admin.patch(f"{group_url}/{group_id}", json={**group_body, "member_ids": []})).status_code == 200
        assert (await reader.get(base)).status_code == 404
        assert (await reader.get(f"/api/knowledge-documents/{first}/chunks")).status_code == 404
        assert {item["id"] for item in (await reader.get("/api/knowledge-bases")).json()} == set()


@pytest.mark.parametrize("change", ["group", "membership", "index"])
async def test_ask_rechecks_sources_in_one_snapshot(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow], monkeypatch: pytest.MonkeyPatch, change: str,
) -> None:
    """在答复的最终查询前提交变更，验证旧的正文和引用都不返回。"""
    app, admin, _ = knowledge_app
    service: KnowledgeService = app.state.knowledge_service
    scope: ResourceScope = app.state.test_scope
    slug, kb_id, (current_id, _, _) = await prepare_revisions(app, scope)
    async with app.state.database.session_factory.begin() as session:
        current = await session.get(KnowledgeDocument, current_id)
        assert current is not None
        current.is_current = True
        current.published_at = datetime.now(UTC)
        run_id = current.active_run_id

    async def retrieve(
        request_scope: ResourceScope, args: KnowledgeSearchArgs, *, controlled: bool = False,
    ) -> KnowledgeSearchResult:
        """用固定的已召回片段隔离模型和向量请求，专测答复出口。"""
        assert request_scope.workspace_id == scope.workspace_id and args.kb_ids == [kb_id] and controlled
        return KnowledgeSearchResult(chunks=[KnowledgeChunk(
            content="本轮质量抽检 5 件", kb_id=kb_id, document_id=current_id,
            document_name="质量制度.txt", index_run_id=run_id,
        )])

    monkeypatch.setattr(service, "retrieve", retrieve)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as reader:
        reader_scope = await add_identity(app, reader, workspace=slug)
        group_url = "/api/knowledge-permission-groups"
        group = {"name": "终态授权验收组", "kind": "department", "member_ids": [str(reader_scope.user_id)]}
        created = await admin.post(group_url, json=group)
        assert created.status_code == 201
        group_id = created.json()["id"]
        assigned = await admin.patch(f"/api/knowledge-bases/{kb_id}/permissions", json={
            "visibility": "restricted", "revision": 0,
            "grants": [{"subject_type": "group", "subject_id": group_id, "roles": ["reader"]}],
        })
        assert assigned.status_code == 200, assigned.text
        ask_url = f"{API}/libraries/{kb_id}/ask"
        question = {"question": "抽检几件？"}
        before = await reader.post(ask_url, json=question)
        assert before.status_code == 200, before.text
        assert before.json()["sources"][0]["document_id"] == str(current_id)
        assert before.headers["cache-control"] == "private, no-store"

        load_kb = service._kb

        async def load_before_change(
            session: AsyncSession, request_scope: ResourceScope, library_id: UUID, *, lock: bool = False,
        ) -> KnowledgeBase:
            """在库记录已读取后，用独立会话提交生效的权限或索引变化。"""
            kb = await load_kb(session, request_scope, library_id, lock=lock)
            if request_scope != reader_scope:
                return kb
            if change == "group":
                revoked = await admin.patch(f"{group_url}/{group_id}", json={**group, "member_ids": []})
                assert revoked.status_code == 200, revoked.text
            elif change == "membership":
                revoked = await admin.post(f"/api/admin/members/{reader_scope.user_id}", json={
                    "role": "member", "status": "revoked",
                })
                assert revoked.status_code == 200, revoked.text
            else:
                async with service.factory.begin() as writer:
                    await writer.execute(update(KnowledgeDocument).where(
                        KnowledgeDocument.id == current_id,
                    ).values(active_run_id=uuid4()))
            return kb

        monkeypatch.setattr(service, "_kb", load_before_change)
        after = await reader.post(ask_url, json=question)
        assert after.status_code == 409, after.text
        assert after.json()["error"]["code"] == "DOCUMENT_CONTROL_SOURCE_CHANGED"
        assert "本轮质量抽检" not in after.text and "sources" not in after.json()
