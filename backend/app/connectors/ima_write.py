"""通过现有问答审批创建 ima 笔记或将笔记导入知识库。"""

import asyncio
import hashlib
import json
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, StringConstraints, field_validator

from app.capabilities.spec import ToolContext, ToolSpec
from app.connectors import ima
from app.connectors.base import ConnectorError, ConnectorToolDef, make_tool_key
from app.schemas.auth import ResourceScope
from app.services.personal_credentials import read_credentials

_LOOKUP_SECONDS = 20
_EXECUTION_SECONDS = 60
_LIST_PAGE_SIZE = 50
_MARKDOWN = 1
_PLAINTEXT = 0
_NOTE_MEDIA = 11
_EXCERPT_LIMIT = 2000
_ID = Annotated[str, Field(min_length=1, max_length=1024, pattern=r"^[^\s\x00-\x1f\x7f]+$")]
_TITLE = Annotated[str, StringConstraints(
    strip_whitespace=True, min_length=1, max_length=150, pattern=r"^[^\x00-\x1f\x7f]+$",
)]


@dataclass(frozen=True)
class _Destination:
    """审批时核实的可写知识库和目录。"""

    name: str
    folders: tuple[tuple[str, str], ...]

    @property
    def display_path(self) -> str:
        """保留完整目录路径以区分同名目录。"""
        return " / ".join(name for _, name in self.folders) if self.folders else "根目录"


@dataclass(frozen=True)
class _Prepared:
    """仅在一次审批调用内保存绑定和已核对的目标。"""

    run_id: UUID
    scope: ResourceScope
    binding: str
    destination: _Destination | None
    note_digest: str | None


class _Input(BaseModel):
    """锁定模型提交的参数，审批后复用同一份输入。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class _Draft(_Input):
    """要保存的标题和 Markdown 正文。"""

    title: _TITLE
    content: Annotated[str, Field(min_length=1, max_length=20000, description="要保存的完整 Markdown 正文")]

    @field_validator("title", "content")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        """阻止空白笔记，同时保留正文中的空格和换行。"""
        if not value.strip() or "\x00" in value:
            raise ValueError("标题和正文必须有可保存的内容")
        return value


class _ExistingNote(_Input):
    """已通过 ima 搜索选定的本人笔记。"""

    note_id: _ID
    title: _TITLE = Field(description="这条笔记在目标知识库中使用的标题")


class CreateNoteArgs(_Draft):
    """将对话正文保存为 ima 笔记。"""

    _prepared: _Prepared | None = PrivateAttr(default=None)


class ImportKnowledgeArgs(_Input):
    """将新正文或既有笔记存到用户选定的可写知识库。"""

    knowledge_base_id: _ID
    folder_id: _ID | None = Field(default=None, description="从目录查询取得的文件夹 ID，根目录省略")
    note: _Draft | _ExistingNote = Field(description="新正文提供 title 和 content，既有笔记提供 note_id 和 title")
    _prepared: _Prepared | None = PrivateAttr(default=None)


WRITE_MODELS: dict[str, type[CreateNoteArgs] | type[ImportKnowledgeArgs]] = {
    "create_note": CreateNoteArgs, "import_knowledge": ImportKnowledgeArgs,
}
_LABELS = {"create_note": "新建 ima 笔记", "import_knowledge": "导入 ima 知识库"}
_DESCRIPTIONS = {
    "create_note": "把完整 Markdown 保存为本人新笔记。审批卡显示标题和正文，批准后创建。",
    "import_knowledge": "把新 Markdown 或本人已有笔记导入已确认的可写知识库及目录。先预览并等待批准。",
}
WRITE_TOOLS = tuple(
    ConnectorToolDef(name, _DESCRIPTIONS[name], model.model_json_schema(), "write", "always")
    for name, model in WRITE_MODELS.items()
)


async def _credentials(context: ToolContext) -> dict[str, str]:
    """重新获取当前用户、工作空间和插件状态对应的凭据。"""
    async with context.factory() as session:
        return await read_credentials(session, context.settings, context.scope, "ima")


def _digest(value: str) -> str:
    """在进程内比对快照，无需保留额外私密副本。"""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _binding(credentials: dict[str, str]) -> str:
    """换绑或更新凭据后，必须重新审批。"""
    return _digest(json.dumps(credentials, sort_keys=True, ensure_ascii=False))


async def _writable_base(identifier: str, credentials: dict[str, str]) -> str:
    """按权限列表逐页寻找目标，读取权限不能代替可写权限。"""
    cursor, seen = "", set()
    while cursor not in seen:
        seen.add(cursor)
        data, _ = await ima.request(
            "wiki", "get_addable_knowledge_base_list", {"cursor": cursor, "limit": _LIST_PAGE_SIZE}, credentials,
        )
        for base in ima.writable_bases(data):
            if base["id"] == identifier:
                return base["name"]
        next_cursor = ima.pagination(data).get("next_cursor")
        if not isinstance(next_cursor, str):
            break
        cursor = next_cursor
    raise ConnectorError("permission_denied", "未在本人可写知识库中找到该目标")


async def _destination(arguments: ImportKnowledgeArgs, credentials: dict[str, str]) -> _Destination:
    """使用官方路径确认指定目录确实位于目标知识库内。"""
    name = await _writable_base(arguments.knowledge_base_id, credentials)
    if arguments.folder_id is None or arguments.folder_id == arguments.knowledge_base_id:
        return _Destination(name, ())
    data, _ = await ima.request(
        "wiki", "get_knowledge_list",
        {"knowledge_base_id": arguments.knowledge_base_id, "folder_id": arguments.folder_id, "cursor": "", "limit": 1},
        credentials,
    )
    _, path = ima.knowledge_folders(data)
    if not path or path[-1]["id"] != arguments.folder_id:
        raise ConnectorError("not_found", "没有核实到目标知识库文件夹")
    return _Destination(name, tuple((item["id"], item["name"]) for item in path
                                   if item["id"] != arguments.knowledge_base_id))


async def _lookup(
    arguments: ImportKnowledgeArgs, credentials: dict[str, str],
) -> tuple[_Destination, str | None]:
    """读取审批所需的目标与本人笔记，查询阶段没有写入。"""
    try:
        async with asyncio.timeout(_LOOKUP_SECONDS):
            destination = await _destination(arguments, credentials)
            if not isinstance(arguments.note, _ExistingNote):
                return destination, None
            data, _ = await ima.request(
                "note", "get_doc_content",
                {"note_id": arguments.note.note_id, "target_content_format": _PLAINTEXT}, credentials,
            )
            content = data.get("content")
            if not isinstance(content, str):
                raise ConnectorError("invalid_output", "ima 未返回可以核对的笔记")
            return destination, content
    except TimeoutError:
        raise ConnectorError("timeout", "核对 ima 写入目标超时") from None


async def approval_preview(arguments: BaseModel, context: ToolContext) -> dict[str, object]:
    """展示实际内容和服务端核实的目标，而不是模型填入的库名。"""
    assert isinstance(arguments, (CreateNoteArgs, ImportKnowledgeArgs))
    credentials = await _credentials(context)
    destination, digest = None, None
    if isinstance(arguments, CreateNoteArgs):
        preview: dict[str, object] = {
            "summary": _LABELS["create_note"], "title": arguments.title, "content_md": arguments.content,
        }
    else:
        destination, original = await _lookup(arguments, credentials)
        preview = {
            "summary": _LABELS["import_knowledge"], "knowledge_base": destination.name,
            "folder_path": destination.display_path, "title": arguments.note.title,
        }
        if isinstance(arguments.note, _Draft):
            preview["content_md"] = arguments.note.content
            preview["effect"] = "新建 ima 笔记后，将它添加到目标知识库。"
        elif original is not None:
            digest = _digest(original)
            preview["note_excerpt"] = original[:_EXCERPT_LIMIT] + ("…" if len(original) > _EXCERPT_LIMIT else "")
            preview["effect"] = "将本人已有笔记添加到目标知识库。"
    arguments._prepared = _Prepared(context.run_id, context.scope, _binding(credentials), destination, digest)
    return preview


def _receipt_id(identifier: object) -> str:
    """确认返回的 ID 可用于后续操作，缺少回执时禁止自动重放。"""
    if (not isinstance(identifier, str) or not 0 < len(identifier) <= 1024
            or not identifier.isprintable() or any(char.isspace() for char in identifier)):
        raise ConnectorError("outcome_unknown", "ima 未返回可验证的写入标识")
    return identifier


async def _create(note: _Draft, credentials: dict[str, str]) -> str:
    """官方导入接口从 Markdown 标题生成笔记标题。"""
    data, _ = await ima.request(
        "note", "import_doc", {"content_format": _MARKDOWN, "content": f"# {note.title}\n\n{note.content}"},
        credentials, write=True,
    )
    return _receipt_id(data.get("note_id"))


async def _add(arguments: ImportKnowledgeArgs, note_id: str, credentials: dict[str, str]) -> str:
    """用确认过的真实笔记 ID 执行单次入库。"""
    body: dict[str, object] = {
        "knowledge_base_id": arguments.knowledge_base_id, "title": arguments.note.title,
        "media_type": _NOTE_MEDIA, "note_info": {"content_id": note_id},
    }
    if arguments.folder_id is not None and arguments.folder_id != arguments.knowledge_base_id:
        body["folder_id"] = arguments.folder_id
    data, _ = await ima.request("wiki", "add_knowledge", body, credentials, write=True)
    return _receipt_id(data.get("media_id"))


async def execute(context: ToolContext, arguments: BaseModel) -> object:
    """一次性消费审批并复查账号、目录和原笔记，再执行写入。"""
    assert isinstance(arguments, (CreateNoteArgs, ImportKnowledgeArgs))
    prepared, arguments._prepared = arguments._prepared, None
    credentials = await _credentials(context)
    if (prepared is None or prepared.run_id != context.run_id or prepared.scope != context.scope
            or prepared.binding != _binding(credentials)):
        raise ConnectorError("approval_target_changed", "ima 绑定或审批身份已变化，请重新确认")
    if isinstance(arguments, CreateNoteArgs):
        return {"status": "note_created", "note_id": await _create(arguments, credentials), "title": arguments.title}

    destination, original = await _lookup(arguments, credentials)
    note_digest = _digest(original) if original is not None else None
    if destination != prepared.destination or note_digest != prepared.note_digest:
        raise ConnectorError("approval_target_changed", "ima 目标或原笔记已变化，请重新确认")
    note = arguments.note
    note_id = await _create(note, credentials) if isinstance(note, _Draft) else note.note_id
    result: dict[str, object] = {
        "note_id": note_id, "title": arguments.note.title, "knowledge_base": destination.name,
        "folder_path": destination.display_path,
    }
    try:
        result["media_id"] = await _add(arguments, note_id, credentials)
    except ConnectorError as exc:
        if isinstance(note, _ExistingNote):
            raise
        # 新笔记已有官方回执，入库失败时保留其 ID，避免下一次又创建一份。
        result["status"] = "import_outcome_unknown" if exc.code == "outcome_unknown" else "note_created_only"
        return result
    result["status"] = "knowledge_imported"
    return result


def audit(arguments: BaseModel, result: object) -> dict[str, object]:
    """时间线只记录业务状态，内容、标识、目标名和凭据不进入通用审计。"""
    return {"status": result["status"]} if isinstance(result, dict) and "status" in result else {}


def tool_spec(name: str) -> ToolSpec:
    """用固定写入策略注册 ima 工具。"""
    return ToolSpec(
        key=make_tool_key("ima", name), version=1, display_name=_LABELS[name], description=_DESCRIPTIONS[name],
        args_model=WRITE_MODELS[name], risk="write", approval="always", timeout_seconds=_EXECUTION_SECONDS,
        quota_per_run=3, handler=execute, audit=audit, approval_preview=approval_preview, child_allowed=False,
        source="connector", connector_key="ima",
    )
