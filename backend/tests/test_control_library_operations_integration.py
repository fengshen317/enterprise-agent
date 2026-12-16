"""真实 PostgreSQL 下验证文控库批量归档、解析配置与管理时间线。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.models.identity import Workspace
from app.models.knowledge import (
    KnowledgeBase,
    KnowledgeDocument,
    KnowledgeIndexRun,
    KnowledgeLibraryGrant,
    KnowledgeMemberGroup,
    KnowledgePermissionAudit,
)
from app.schemas.auth import ResourceScope
from app.services.knowledge_native import NativeKnowledge
from tests.auth_helpers import add_identity
from tests.test_document_control_integration import prepare_revisions
from tests.test_knowledge_integration import FakeRagflow
from tests.test_knowledge_integration import knowledge_app as knowledge_app

pytestmark = pytest.mark.integration


async def test_batch_folder_parse_settings_and_activity(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow],
) -> None:
    """跨库文件使整批回滚，保存策略后按权限聚合真实审计记录。"""
    app, admin, _ = knowledge_app
    scope: ResourceScope = app.state.test_scope
    _, library_id, versions = await prepare_revisions(app, scope, name=f"质量规范-{uuid4().hex[:8]}")
    _, other_id, other_versions = await prepare_revisions(app, scope, name=f"工艺规范-{uuid4().hex[:8]}")
    folder = await admin.post(f"/api/knowledge-bases/{library_id}/folders", json={"name": "标准", "parent_id": None})
    assert folder.status_code == 201, folder.text
    folder_id = folder.json()["id"]
    batch_url = f"/api/knowledge-bases/{library_id}/documents/batch-folder"
    cross = await admin.patch(batch_url, json={"document_ids": [str(versions[0]), str(other_versions[0])],
                                                "folder_id": folder_id})
    assert cross.status_code == 404
    async with app.state.database.session_factory() as session:
        assert (await session.get(KnowledgeDocument, versions[0])).folder_id is None
    duplicate = await admin.patch(batch_url, json={"document_ids": [str(versions[0]), str(versions[1])],
                                                    "folder_id": folder_id})
    assert duplicate.status_code == 422
    moved = await admin.patch(batch_url, json={"document_ids": [str(versions[0])], "folder_id": folder_id})
    assert moved.status_code == 200 and moved.json() == {"moved": 1}
    async with app.state.database.session_factory() as session:
        rows = await session.scalars(select(KnowledgeDocument).where(KnowledgeDocument.id.in_(versions)))
        assert all(str(item.folder_id) == folder_id for item in rows)
        assert (await session.get(KnowledgeDocument, other_versions[0])).folder_id is None
    settings_url = f"/api/knowledge-bases/{library_id}/native-parse-settings"
    configured = await admin.patch(settings_url, json={"max_chunk_characters": 1024,
                                                       "long_span_overlap_characters": 32})
    assert configured.status_code == 200, configured.text
    assert configured.json()["native_parse_settings"]["max_chunk_characters"] == 1024
    assert (await admin.get(f"/api/knowledge-bases/{library_id}")).json()["native_parse_settings"] == {
        "max_chunk_characters": 1024, "long_span_overlap_characters": 32,
        "visual_parse_enabled": True, "visual_profile_id": None, "image_policy": None,
        "parent_characters": 1500, "structure_enabled": True, "chunk_options": None,
    }
    async with app.state.database.session_factory.begin() as session:
        # 审批用的空库没有向量模型，索引测试需模拟真实建库时的模型绑定。
        library = await session.get(KnowledgeBase, library_id)
        assert library
        library.embedding_model = "test-embedding"
        library.embedding_revision = "v1"
        current = await session.get(KnowledgeDocument, versions[2], with_for_update=True)
        assert current
        current.is_current = True
    worker = NativeKnowledge(app.state.database.session_factory, app.state.knowledge_service.settings, None, None)
    app.state.knowledge_service.native = worker
    reparse_url = f"/api/knowledge-bases/{library_id}/reparse-documents"
    reparsed = await admin.post(reparse_url, json={})
    assert reparsed.status_code == 200, reparsed.text
    assert [item["id"] for item in reparsed.json() if item["status"] == "uploaded"] == [str(versions[2])]
    async with app.state.database.session_factory.begin() as session:
        group = KnowledgeMemberGroup(workspace_id=scope.workspace_id, name=f"试点组-{uuid4().hex[:8]}",
                                     kind="department")
        session.add(group)
        await session.flush()
        session.add(KnowledgeLibraryGrant(
            kb_id=library_id, workspace_id=scope.workspace_id, subject_type="group", subject_id=group.id,
            role="reader",
        ))
        session.add(KnowledgePermissionAudit(
            workspace_id=scope.workspace_id, actor_id=scope.user_id, target_id=group.id,
            action="group_updated", details={"member_ids": []},
        ))
        session.add(KnowledgePermissionAudit(
            workspace_id=scope.workspace_id, actor_id=scope.user_id, target_id=versions[0],
            action="readers_updated", details={"readers": [str(scope.user_id)]},
        ))
        queued = await session.get(KnowledgeDocument, versions[2], with_for_update=True)
        assert queued
        assert queued.status == "uploaded" and queued.index_attempt == 0
        queued.updated_at = datetime(2000, 1, 1, tzinfo=UTC)
    work = await worker._claim()
    assert work and work.document_id == versions[2]
    assert (work.max_chunk_characters, work.overlap_characters) == (1024, 32)
    await worker._mark_failure(work, "KNOWLEDGE_PARSE_FAILED", "测试解析失败", False)
    async with app.state.database.session_factory() as session:
        run = await session.get(KnowledgeIndexRun, work.id)
        assert run and run.status == "failed" and run.error_code == "KNOWLEDGE_PARSE_FAILED"
    expired_id = uuid4()
    async with app.state.database.session_factory.begin() as session:
        queued = await session.get(KnowledgeDocument, versions[2], with_for_update=True)
        assert queued
        queued.status = "parsing"
        queued.index_attempt = 3
        queued.pending_run_id = expired_id
        queued.index_lease_until = datetime.now(UTC) - timedelta(seconds=1)
        session.add(KnowledgeIndexRun(
            id=expired_id, workspace_id=scope.workspace_id, kb_id=library_id, document_id=versions[2],
            attempt=3, status="running", max_chunk_characters=1024, overlap_characters=32,
        ))
    assert await worker._claim() is None
    async with app.state.database.session_factory() as session:
        expired = await session.get(KnowledgeIndexRun, expired_id)
        assert expired and expired.status == "failed" and expired.error_code == "KNOWLEDGE_INDEX_TIMEOUT"
    activity_url = f"/api/document-control/libraries/{library_id}/activity"
    activity = await admin.get(activity_url)
    assert activity.status_code == 200, activity.text
    assert {item["category"] for item in activity.json()} >= {"permission", "index"}
    assert any(item["event_type"] == "group_updated" for item in activity.json())
    assert not any("details" in item for item in activity.json())
    assert (await admin.get(f"/api/document-control/libraries/{other_id}/activity")).json() == []
    async with app.state.database.session_factory() as session:
        slug = await session.scalar(select(Workspace.slug).where(Workspace.id == scope.workspace_id))
    assert slug
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as member_client:
        await add_identity(app, member_client, workspace=slug)
        assert (await member_client.get(activity_url)).status_code in {403, 404}
        assert (await member_client.patch(settings_url, json={
            "max_chunk_characters": 512, "long_span_overlap_characters": 64,
        })).status_code in {403, 404}
        assert (await member_client.post(reparse_url, json={})).status_code in {403, 404}
        assert (await member_client.patch(batch_url, json={
            "document_ids": [str(versions[0])], "folder_id": None,
        })).status_code in {403, 404}
