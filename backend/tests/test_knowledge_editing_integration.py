"""在线草稿、回调与文控发行的 HTTP 和 PostgreSQL 集成测试。"""

import hashlib
from datetime import UTC, datetime
from io import BytesIO
from types import SimpleNamespace
from uuid import UUID, uuid4
from zipfile import ZipFile

import pytest
from botocore.response import StreamingBody
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from pypdf import PdfWriter
from sqlalchemy import func, select

from app.models.knowledge import KnowledgeDocument, KnowledgePermissionAudit
from app.models.system import SystemMetadata
from app.schemas.auth import ResourceScope
from app.services.knowledge import KnowledgeService
from app.services.knowledge_editing import OFFICE_RELEASE_HOLD_KEY, OFFICE_RELEASE_LOCK
from app.services.knowledge_objects import KnowledgeObjectInfo, KnowledgeObjectRead
from app.services.knowledge_office import DOCX_MIME, KnowledgeOffice, blank_docx
from app.services.knowledge_visual_profiles import KnowledgeVisualProfiles
from app.services.task_runtime import SCHEDULER_LOCK
from tests.auth_helpers import add_identity
from tests.test_document_control_integration import prepare_revisions
from tests.test_knowledge_integration import FakeRagflow
from tests.test_knowledge_integration import knowledge_app as knowledge_app


class OfficeObjectFixture:
    """以字节级对象替身隔离存储协议，数据库和权限接口沿用真实实现。"""

    def __init__(self) -> None:
        """初始化仅用于本次测试的私有原件。"""
        self.data: dict[str, tuple[bytes, str, str]] = {}

    async def put(self, key: str, content: bytes, content_type: str, sha256: str) -> None:
        """写入并保留类型及哈希，使生产校验仍可执行。"""
        self.data[key] = (content, content_type, sha256)

    async def head(self, key: str) -> KnowledgeObjectInfo:
        """返回对象读回校验使用的精确元数据。"""
        content, kind, digest = self.data[key]
        return KnowledgeObjectInfo(kind, len(content), digest)

    async def read(self, key: str, *, max_bytes: int) -> bytes:
        """按服务请求的大小限制返回原件。"""
        content = self.data[key][0]
        assert len(content) <= max_bytes
        return content

    async def open(self, key: str, byte_range: str | None) -> KnowledgeObjectRead:
        """按生产下载接口提供流响应。"""
        assert byte_range is None
        content, kind, _ = self.data[key]
        return KnowledgeObjectRead(200, kind, len(content), None, StreamingBody(BytesIO(content), len(content)))


def _sample_docx(text: str) -> bytes:
    """在应用模板里放入可比较的单段正文。"""
    result = BytesIO()
    with ZipFile(BytesIO(blank_docx())) as before, ZipFile(result, "w") as after:
        for part in before.namelist():
            content = before.read(part)
            if part == "word/document.xml":
                content = content.replace(b"<w:p/>", f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>".encode())
            after.writestr(part, content)
    return result.getvalue()


async def test_office_session_freeze_and_release(
    knowledge_app: tuple[FastAPI, AsyncClient, FakeRagflow],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """校验两名编辑者绑定同一快照，迟到保存无法替换送审原件。"""
    app, admin, _ = knowledge_app
    scope: ResourceScope = app.state.test_scope
    slug, kb_id, _ = await prepare_revisions(app, scope)
    knowledge: KnowledgeService = app.state.knowledge_service
    settings = knowledge.settings.model_copy(update={
        "knowledge_editor_url": "https://office.test",
        "knowledge_editor_internal_url": "http://documentserver",
        "knowledge_editor_platform_url": "http://api:8000",
        "knowledge_editor_secret": SecretStr("e" * 32),
    })
    office = KnowledgeOffice.configured(settings)
    assert office is not None
    monkeypatch.setattr(knowledge, "settings", settings)
    objects = OfficeObjectFixture()
    # 保存回调需要读取真实的视觉档案，才能校验冻结版本的解析配置。
    profiles = KnowledgeVisualProfiles(app.state.database.session_factory, settings)
    monkeypatch.setattr(knowledge, "native", SimpleNamespace(objects=objects, visual_profiles=profiles))
    url = f"/api/knowledge-bases/{kb_id}"
    transport = ASGITransport(app=app)
    async with (
        AsyncClient(transport=transport, base_url="http://test") as peer,
        AsyncClient(transport=transport, base_url="http://test") as reviewer,
    ):
        collaborator = await add_identity(app, peer, workspace=slug)
        approver = await add_identity(app, reviewer, workspace=slug)
        policy = {"visibility": "restricted", "revision": 0, "grants": [
            {"subject_type": "user", "subject_id": str(scope.user_id), "roles": ["contributor", "publisher"]},
            {"subject_type": "user", "subject_id": str(collaborator.user_id), "roles": ["contributor", "reviewer"]},
            {"subject_type": "user", "subject_id": str(approver.user_id), "roles": ["reviewer"]},
        ]}
        assert (await admin.patch(f"{url}/permissions", json=policy)).status_code == 200
        before = (await admin.get(f"{url}/permissions")).json()
        assert not before["online_editing_enabled"]
        assert not (await peer.get(f"{url}/drafts")).json()["editor_available"]
        assert (await admin.post(f"{url}/drafts", json={"name": "检验规则"})).status_code == 409
        rollout = f"{url}/online-editing"
        assert (await peer.put(rollout, json={"enabled": True})).status_code == 403
        assert (await admin.put(rollout, json={"enabled": True})).status_code == 204
        assert (await admin.put(rollout, json={"enabled": True})).status_code == 204
        assert (await peer.get(f"{url}/drafts")).json()["editor_available"]
        created = await admin.post(f"{url}/drafts", json={"name": "检验规则"})
        assert created.status_code == 200, created.text
        draft_id = created.json()["id"]
        draft_url = f"/api/knowledge-drafts/{draft_id}"
        assert (await peer.get(draft_url)).status_code == 404
        collaborators = await admin.put(f"{draft_url}/collaborators", json={"user_ids": [str(collaborator.user_id)]})
        assert collaborators.status_code == 200, collaborators.text
        assert (await peer.get(f"{url}/drafts")).json()["items"][0]["id"] == draft_id
        async with knowledge.factory.begin() as session:
            await session.execute(select(func.pg_advisory_xact_lock(*OFFICE_RELEASE_LOCK)))
            during_reservation = await admin.post(f"{draft_url}/editor-sessions")
            assert during_reservation.status_code == 503
        future_deadline = str(int(datetime.now(UTC).timestamp()) + 600)
        async with knowledge.factory.begin() as session:
            session.add(SystemMetadata(key=OFFICE_RELEASE_HOLD_KEY, value=future_deadline))
        delayed = await admin.post(f"{draft_url}/editor-sessions")
        assert delayed.status_code == 503
        assert delayed.json()["error"]["code"] == "KNOWLEDGE_EDITOR_MAINTENANCE"
        async with knowledge.factory.begin() as session:
            hold = await session.get(SystemMetadata, OFFICE_RELEASE_HOLD_KEY)
            assert hold is not None
            hold.value = "0"
        async with knowledge.factory.begin() as session:
            # 正常 API 进程长期持有调度锁，拿到它仍应允许用户进编辑器。
            await session.execute(select(func.pg_advisory_xact_lock(SCHEDULER_LOCK)))
            sessions = [await client.post(f"{draft_url}/editor-sessions") for client in (admin, peer)]
        assert all(item.status_code == 200 for item in sessions), [item.text for item in sessions]
        owner, coauthor = [item.json() for item in sessions]
        assert owner["config"]["document"]["key"] == coauthor["config"]["document"]["key"]
        assert owner["config"]["editorConfig"]["user"] != coauthor["config"]["editorConfig"]["user"]
        async with knowledge.factory.begin() as session:
            hold = await session.get(SystemMetadata, OFFICE_RELEASE_HOLD_KEY)
            assert hold is not None
            hold.value = future_deadline
        denied = await peer.post(f"{draft_url}/editor-sessions")
        assert denied.status_code == 503
        assert (await admin.put(rollout, json={"enabled": False})).status_code == 204
        paused = (await peer.get(f"{url}/drafts")).json()
        assert not paused["editor_available"] and paused["items"][0]["id"] == draft_id
        assert (await peer.post(f"{draft_url}/editor-sessions")).status_code == 409
        assert (await admin.get(f"{url}/permissions")).json() == before
        epoch = owner["epoch"]
        end = await admin.post(f"{draft_url}/freeze", json={"epoch": epoch, "change_summary": "更新抽检"})
        assert end.json()["status"] == "finalizing", end.text
        assert (await peer.post(f"{draft_url}/editor-sessions")).status_code == 409

        final = _sample_docx("抽检数量为 8 件")

        async def download(self: KnowledgeOffice, url: str, limit: int) -> bytes:
            """为回调按地址提供不同的原件，保留完整冻结与入库路径。"""
            return final if url.endswith("/final.docx") else _sample_docx("中间保存")

        monkeypatch.setattr(KnowledgeOffice, "download", download)

        async def callback(status: int, name: str) -> dict[str, int]:
            """以文档服务的签名协议驱动模拟保存。"""
            token = office.sign({"operation": "callback", "payload": {
                "status": status, "url": f"http://documentserver/{name}.docx",
                "key": owner["config"]["document"]["key"],
            }})
            saved = await admin.post(
                f"/api/knowledge-office/callback/{draft_id}/{epoch}",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert saved.status_code == 200, saved.text
            return saved.json()

        assert await callback(6, "intermediate") == {"error": 0}
        assert (await admin.get(draft_url)).json()["document_id"] is None
        assert await callback(2, "final") == {"error": 0}
        frozen = (await admin.get(draft_url)).json()
        assert frozen["status"] == "frozen"
        assert await callback(6, "late") == {"error": 0}
        document_id = frozen["document_id"]
        assert (await admin.get(f"/api/knowledge-documents/{document_id}/file")).content == final
        pages_path = f"/api/knowledge-documents/{document_id}/preview-page-count"
        assert (await admin.get(pages_path)).json() is None

        pdf = PdfWriter()
        pdf.add_blank_page(width=595, height=842)
        pdf.add_blank_page(width=595, height=842)
        pdf_file = BytesIO()
        pdf.write(pdf_file)
        rendered = pdf_file.getvalue()
        preview_key = f"test/previews/{document_id}.pdf"
        await objects.put(preview_key, rendered, "application/pdf", hashlib.sha256(rendered).hexdigest())

        async with knowledge.factory.begin() as session:
            version = await session.get(KnowledgeDocument, UUID(document_id))
            assert version is not None
            version.active_run_id = uuid4()
            version.status = "ready"
            version.updated_at = datetime.now(UTC)
            version.preview_key, version.preview_status = preview_key, "ready"
        assert (await admin.get(pages_path)).json() == 2
        assert (await reviewer.get(pages_path)).status_code == 404
        workflow_url = f"/api/document-control/documents/{document_id}"
        assert (await admin.post(
            f"{workflow_url}/submit", json={"reviewer_id": str(collaborator.user_id)},
        )).status_code == 422
        assert (await admin.post(
            f"{workflow_url}/submit", json={"reviewer_id": str(approver.user_id)},
        )).status_code == 204
        assert (await reviewer.post(f"{workflow_url}/decide", json={"decision": "approve"})).status_code == 204
        assert (await admin.post(
            f"{workflow_url}/release", json={"recipient_ids": [str(collaborator.user_id)]},
        )).status_code == 204
        assert (await peer.get(f"/api/knowledge-documents/{document_id}/file")).content == final
        acl = f"/api/knowledge-documents/{document_id}/readers"
        access = {"user_ids": [str(scope.user_id), str(approver.user_id)]}
        narrowed = await admin.post(acl, json=access)
        assert narrowed.status_code == 200, narrowed.text
        assert (await peer.get(f"/api/knowledge-documents/{document_id}/file")).status_code == 404
        assert (await reviewer.get(f"/api/knowledge-documents/{document_id}/file")).content == final
        retry = await knowledge.upload(
            scope, kb_id, frozen["name"], final, DOCX_MIME,
            change_summary="更新抽检", idempotency_key=draft_id, enforce_expected_current=True,
            editor_user_ids=(scope.user_id, collaborator.user_id),
        )
        assert str(retry.id) == document_id and retry.restricted
        async with knowledge.factory() as session:
            audits = await session.scalars(select(KnowledgePermissionAudit).where(
                KnowledgePermissionAudit.target_id == UUID(str(kb_id)),
                KnowledgePermissionAudit.action == "editor_toggled",
            ).order_by(KnowledgePermissionAudit.created_at))
            assert [audit.details for audit in audits] == [{"enabled": True}, {"enabled": False}]
