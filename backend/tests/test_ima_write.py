"""测试 ima 笔记和入库的审批、官方协议和部分回执。"""

from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, call
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from app.capabilities.spec import ToolContext
from app.connectors import ima, ima_write
from app.connectors.base import ConnectorError
from app.schemas.auth import ResourceScope

_CREDENTIALS = {"client_id": "test-client", "api_key": "test-key"}
_BASE = {"addable_knowledge_base_list": [{"id": "kb-1", "name": "项目知识库"}]}
_FOLDER = {"current_path": [{"folder_id": "folder-a", "name": "会议纪要"}]}


async def test_directory_query_uses_only_known_folder_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    """读取工具给询问卡提供真实选项，不把条目和授权数据混入目录。"""
    data = {
        "knowledge_list": [
            {"folder_info": {"folder_id": "folder-child", "name": "纪要"}},
            {"media_id": "document", "title": "应排除的文档", "headers": {"Authorization": "private"}},
        ],
        "current_path": [{"folder_id": "folder-parent", "name": "项目"}],
        "next_cursor": "page-2", "is_end": False,
    }
    request = AsyncMock(return_value=(data, 200))
    monkeypatch.setattr(ima, "request", request)
    result = await ima.invoke("get_knowledge_list", {"knowledge_base_id": "kb-1"}, _CREDENTIALS)
    assert result == {
        "source": "腾讯 ima", "items": [{"id": "folder-child", "name": "纪要"}],
        "path": [{"id": "folder-parent", "name": "项目"}], "next_cursor": "page-2", "is_end": False,
    }
    request.assert_awaited_once_with(
        "wiki", "get_knowledge_list", {"knowledge_base_id": "kb-1", "cursor": "", "limit": 20}, _CREDENTIALS,
    )


@pytest.fixture
def context(monkeypatch: pytest.MonkeyPatch) -> ToolContext:
    """提供可信的运行范围，替换实际个人凭据读取。"""
    monkeypatch.setattr(ima_write, "_credentials", AsyncMock(return_value=_CREDENTIALS))
    return cast(ToolContext, SimpleNamespace(run_id=uuid4(), scope=ResourceScope(uuid4(), uuid4())))


async def test_create_note_uses_exact_markdown_after_preview(
    context: ToolContext, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """审批预览不写入，原样保存正文且一次审批只能消费一次。"""
    invoke = AsyncMock(return_value=({"note_id": "new-note"}, 200))
    monkeypatch.setattr(ima, "request", invoke)
    args = ima_write.CreateNoteArgs(title="纪要", content="第一行\n\n  第二行")
    assert (await ima_write.approval_preview(args, context))["content_md"] == args.content
    invoke.assert_not_called()
    result = await ima_write.execute(context, args)
    invoke.assert_awaited_once_with(
        "note", "import_doc", {"content_format": 1, "content": "# 纪要\n\n第一行\n\n  第二行"},
        _CREDENTIALS, write=True,
    )
    assert result == {"status": "note_created", "note_id": "new-note", "title": "纪要"}
    assert ima_write.audit(args, result) == {"status": "note_created"}
    with pytest.raises(ConnectorError, match="重新确认"):
        await ima_write.execute(context, args)


@pytest.mark.parametrize(("failure", "status"), [
    (None, "knowledge_imported"),
    ("permission_denied", "note_created_only"),
    ("outcome_unknown", "import_outcome_unknown"),
])
async def test_import_tracks_new_note_and_actual_target(
    context: ToolContext, monkeypatch: pytest.MonkeyPatch, failure: str | None, status: str,
) -> None:
    """一次审批包含新建笔记和添加，分别处理明确失败与缺少回执。"""
    final = ConnectorError(failure, "fixture") if failure else ({"media_id": "new-media"}, 200)
    request = AsyncMock(side_effect=[
        ({"is_end": False, "next_cursor": "page-2"}, 200), (_BASE, 200), (_FOLDER, 200),
        (_BASE, 200), (_FOLDER, 200), ({"note_id": "new-note"}, 200), final,
    ])
    monkeypatch.setattr(ima, "request", request)
    args = ima_write.ImportKnowledgeArgs.model_validate({
        "knowledge_base_id": "kb-1", "folder_id": "folder-a",
        "note": {"title": "纪要", "content": "已经确认的正文"},
    })
    preview = await ima_write.approval_preview(args, context)
    assert preview["knowledge_base"] == "项目知识库" and preview["folder_path"] == "会议纪要"
    assert all("write" not in item.kwargs for item in request.await_args_list)
    result = await ima_write.execute(context, args)
    assert isinstance(result, dict) and result["status"] == status and result["note_id"] == "new-note"
    assert "media_id" in result if failure is None else "media_id" not in result
    assert ima_write.audit(args, result) == {"status": status}
    assert request.await_args == call("wiki", "add_knowledge", {
        "media_type": 11, "title": "纪要", "knowledge_base_id": "kb-1", "folder_id": "folder-a",
        "note_info": {"content_id": "new-note"},
    }, _CREDENTIALS, write=True)
    assert len([item for item in request.await_args_list if item.kwargs.get("write")]) == 2


async def test_existing_note_import_rechecks_original(
    context: ToolContext, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证原笔记归属和内容，已有笔记入库无需再创建，变更后要求重新审批。"""
    request = AsyncMock(side_effect=[
        (_BASE, 200), ({"content": "本人笔记"}, 200),
        (_BASE, 200), ({"content": "被修改后的笔记"}, 200),
    ])
    monkeypatch.setattr(ima, "request", request)
    args = ima_write.ImportKnowledgeArgs.model_validate({
        "knowledge_base_id": "kb-1", "note": {"title": "原笔记", "note_id": "existing-note"},
    })
    preview = await ima_write.approval_preview(args, context)
    assert preview["note_excerpt"] == "本人笔记" and preview["folder_path"] == "根目录"
    with pytest.raises(ConnectorError, match="重新确认"):
        await ima_write.execute(context, args)
    assert all("write" not in item.kwargs for item in request.await_args_list)


async def test_existing_note_adds_without_new_note(
    context: ToolContext, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """已有笔记入库仅发出一次写请求，并按根目录协议省略文件夹。"""
    request = AsyncMock(side_effect=[
        (_BASE, 200), ({"content": "本人笔记"}, 200), (_BASE, 200), ({"content": "本人笔记"}, 200),
        ({"media_id": "receipt"}, 200),
    ])
    monkeypatch.setattr(ima, "request", request)
    args = ima_write.ImportKnowledgeArgs.model_validate({
        "knowledge_base_id": "kb-1", "note": {"title": "原笔记", "note_id": "existing-note"},
    })
    await ima_write.approval_preview(args, context)
    result = await ima_write.execute(context, args)
    assert isinstance(result, dict) and result["status"] == "knowledge_imported"
    assert request.await_args == call("wiki", "add_knowledge", {
        "media_type": 11, "title": "原笔记", "knowledge_base_id": "kb-1", "note_info": {"content_id": "existing-note"},
    }, _CREDENTIALS, write=True)


async def test_writable_directory_is_required_before_approval(
    context: ToolContext, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """目录必须确实属于选定的可写知识库。"""
    request = AsyncMock(side_effect=[(_BASE, 200), ({"current_path": []}, 200)])
    monkeypatch.setattr(ima, "request", request)
    args = ima_write.ImportKnowledgeArgs.model_validate({
        "knowledge_base_id": "kb-1", "folder_id": "wrong", "note": {"title": "纪要", "content": "新内容"},
    })
    with pytest.raises(ConnectorError, match="目标知识库文件夹"):
        await ima_write.approval_preview(args, context)
    assert all("write" not in item.kwargs for item in request.await_args_list)


async def test_write_transport_distinguishes_rejection_from_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    """向固定腾讯接口发送凭据，按回执区分拒绝和可能已写入。"""
    original = httpx.AsyncClient
    responses = iter([httpx.Response(403), httpx.Response(503), httpx.Response(200, json={"code": 0})])

    def transport(request: httpx.Request) -> httpx.Response:
        """校验正式 URL 和协议版本，再返回模拟响应。"""
        assert str(request.url) == "https://ima.qq.com/openapi/note/v1/import_doc"
        assert request.headers["ima-openapi-ctx"] == "skill_version=1.1.10"
        return next(responses)

    def client(**kwargs: object) -> httpx.AsyncClient:
        """保留 HTTPX 正常序列化，拦截实际网络。"""
        assert kwargs["follow_redirects"] is False
        return original(transport=httpx.MockTransport(transport))

    monkeypatch.setattr(ima.httpx, "AsyncClient", client)
    for expected in ("permission_denied", "outcome_unknown", "outcome_unknown"):
        with pytest.raises(ConnectorError) as error:
            await ima.request(
                "note", "import_doc", {"content_format": 1, "content": "# 笔记"}, _CREDENTIALS, write=True,
            )
        assert error.value.code == expected


def test_note_body_may_not_be_blank_or_mixed() -> None:
    """禁止空笔记，也不允许同时指定已有笔记和新正文。"""
    with pytest.raises(ValidationError):
        ima_write.CreateNoteArgs(title="纪要", content="  \n")
    with pytest.raises(ValidationError):
        ima_write.ImportKnowledgeArgs.model_validate({
            "knowledge_base_id": "kb-1", "note": {"title": "纪要", "note_id": "existing", "content": "正文"},
        })
