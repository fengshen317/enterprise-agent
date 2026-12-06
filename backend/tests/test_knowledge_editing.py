"""保存协议与文档编辑服务之间的授权边界。"""

import json
import logging
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.cli.knowledge_editor_check import check_editor
from app.core.config import Settings
from app.core.errors import ApplicationError
from app.core.logging import OfficeTicketAccessFilter
from app.models.identity import User
from app.models.knowledge import KnowledgeDocument
from app.models.knowledge_editing import KnowledgeEditCheckpoint, KnowledgeEditDraft
from app.schemas.auth import ResourceScope
from app.schemas.knowledge_editing import EditorCallback
from app.services.knowledge import KnowledgeService
from app.services.knowledge_editing import KnowledgeEditingService
from app.services.knowledge_office import KnowledgeOffice, blank_docx, validate_docx


@pytest.fixture
def configured_office() -> KnowledgeOffice:
    """构造签名启用、内外地址不同的编辑服务配置。"""
    office = KnowledgeOffice.configured(Settings(
        knowledge_editor_url="https://browser.test/office",
        knowledge_editor_internal_url="http://documentserver",
        knowledge_editor_platform_url="http://api:8000",
        knowledge_editor_secret=SecretStr("K" * 32),
    ))
    assert office is not None
    return office


@pytest.mark.parametrize("jwt_required", [True, False])
async def test_editor_connection_requires_jwt(configured_office: KnowledgeOffice, jwt_required: bool) -> None:
    """即使版本接口可访问，关闭 JWT 验证的编辑器也不能通过预检。"""
    def respond(request: httpx.Request) -> httpx.Response:
        """模拟版本接口，并使用同一份配置判断签名是否正确。"""
        assert str(request.url) == "http://documentserver/command"
        assert json.loads(request.content) == {"c": "version"}
        try:
            claims = configured_office._bearer(request.headers["Authorization"])
        except ApplicationError:
            if jwt_required:
                return httpx.Response(200, json={"error": 6})
        else:
            assert claims["operation"] == "command" and claims["payload"] == {"c": "version"}
        return httpx.Response(200, json={"error": 0, "version": "10.0.0.169"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        if jwt_required:
            assert await check_editor(client, configured_office) == "10.0.0.169"
        else:
            with pytest.raises(ApplicationError, match="未能确认编辑器拒绝错误签名"):
                await check_editor(client, configured_office)


def test_office_tickets_require_editor_signature(configured_office: KnowledgeOffice) -> None:
    """下载 JWT 必须是文档服务对具体取件地址的授权。"""
    office = configured_office
    scope = ResourceScope(uuid4(), uuid4())
    draft_id = uuid4()
    address = office.signed_source(scope, draft_id, "draft", 2)
    ticket = parse_qs(urlsplit(address).query)["ticket"][0]
    auth = "Bearer " + office.sign({"payload": {"url": address}, "operation": "download"})
    scoped = office.access_ticket(ticket, auth)
    assert scoped.scope == scope
    assert scoped.target == draft_id
    assert scoped.epoch == 2
    with pytest.raises(ApplicationError, match="凭证无效"):
        office.access_ticket(ticket, "")
    wrong_url = "Bearer " + office.sign({"payload": {"url": f"{address}1"}, "operation": "download"})
    with pytest.raises(ApplicationError, match="凭证用途无效"):
        office.access_ticket(ticket, wrong_url)
    assert office._internal_source("https://browser.test/office/cache/document?key=x") == (
        "http://documentserver/cache/document?key=x"
    )
    with pytest.raises(ApplicationError, match="保存地址无效"):
        office._internal_source("https://untrusted.test/office/cache/document")


def test_office_callback_validates_operation_and_signature(configured_office: KnowledgeOffice) -> None:
    """只使用签名载荷，拒绝其他用途与被篡改的签名。"""
    office = configured_office
    payload = {"key": "draft", "status": 4}
    token = office.sign({"payload": payload, "operation": "callback"})
    assert office.callback(f"Bearer {token}").status == 4
    other = office.sign({"payload": payload, "operation": "download"})
    with pytest.raises(ApplicationError, match="未通过验证"):
        office.callback(f"Bearer {other}")
    with pytest.raises(ApplicationError, match="凭证无效"):
        office.callback(f"Bearer {token}!")


def test_editor_template_and_http_log_ticket_filter() -> None:
    """空白模板有效，日志仅保留原件路径。"""
    validate_docx(blank_docx(), 100_000)
    with pytest.raises(ApplicationError, match="有效"):
        validate_docx(b"not a document", 100_000)
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, "log", 1, '%s - "%s %s HTTP/%s" %s',
        ("local", "GET", "/api/knowledge-office/content?ticket=temporary", "1.1", 200), None,
    )
    assert OfficeTicketAccessFilter().filter(record)
    assert "/api/knowledge-office/content " in record.getMessage()
    assert "temporary" not in record.getMessage()


@pytest.mark.asyncio
async def test_document_comparison_uses_the_signed_in_member(configured_office: KnowledgeOffice) -> None:
    """只读比较沿用当前用户，编辑器可以直接打开历史差异。"""
    scope = ResourceScope(uuid4(), uuid4())
    session = AsyncMock(spec=AsyncSession)
    session.get.return_value = User(id=scope.user_id, display_name="文控审核人")
    before = KnowledgeDocument(id=uuid4(), name="来料规范.docx")
    after = configured_office.signed_source(scope, uuid4(), "version")

    result = await KnowledgeEditingService._comparison_config(
        session, configured_office, scope, before, "comparison", after,
    )

    assert result.config["editorConfig"] == {
        "mode": "view", "lang": "zh", "user": {"id": str(scope.user_id), "name": "文控审核人"},
    }
    assert result.config["document"]["permissions"]["edit"] is False
    assert result.comparison["url"] == after


@pytest.mark.asyncio
async def test_forcesave_cannot_confirm_freeze(
    configured_office: KnowledgeOffice, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """完成编辑等待状态 2，状态 6 只能更新可恢复检查点。"""
    service = KnowledgeEditingService(AsyncMock(spec=KnowledgeService, settings=Settings(), factory=AsyncMock()))
    draft = KnowledgeEditDraft(
        id=uuid4(), status="finalizing", office_open=True, epoch=2,
        updated_at=datetime.now(UTC), epoch_participant_ids=[str(uuid4())],
    )
    session = AsyncMock(spec=AsyncSession)
    checkpoint = AsyncMock()
    download = AsyncMock(return_value=blank_docx())
    monkeypatch.setattr(service, "_write_checkpoint", checkpoint)
    monkeypatch.setattr(KnowledgeOffice, "download", download)
    source = "http://documentserver/cache/current.docx"
    assert not await service._save_callback(
        session, configured_office, draft, EditorCallback(key="draft", status=6, url=source),
    )
    assert draft.office_open
    checkpoint.assert_awaited_once_with(session, draft, download.return_value, "intermediate")
    assert await service._save_callback(
        session, configured_office, draft, EditorCallback(key="draft", status=2, url=source),
    )
    assert not draft.office_open
    assert draft.epoch_participant_ids == []
    checkpoint.assert_awaited_with(session, draft, download.return_value, "final")


@pytest.mark.asyncio
async def test_close_without_edits_uses_the_same_epoch_original(configured_office: KnowledgeOffice) -> None:
    """无变更关闭时不拿某次中间保存充当最终版。"""
    service = KnowledgeEditingService(AsyncMock(spec=KnowledgeService, settings=Settings(), factory=AsyncMock()))
    draft = KnowledgeEditDraft(
        id=uuid4(), status="finalizing", office_open=True, epoch=2, checkpoint_key="intermediate",
        checkpoint_sha256="b" * 64, updated_at=datetime.now(UTC), epoch_participant_ids=[],
    )
    session = AsyncMock(spec=AsyncSession)
    session.scalar.return_value = KnowledgeEditCheckpoint(
        draft_id=draft.id, epoch=2, object_key="initial", sha256="a" * 64, saved_at=datetime.now(UTC),
        kind="initial",
    )
    assert await service._save_callback(session, configured_office, draft, EditorCallback(key="draft", status=4))
    assert draft.checkpoint_key == "initial"
    assert draft.checkpoint_sha256 == "a" * 64
