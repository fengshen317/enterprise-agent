"""受控 Office 在线编辑、保存回调和只读版本对比接口。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, Form, Header, Request, Response, UploadFile

from app.api.auth import ScopeDependency
from app.api.knowledge import service as knowledge_service
from app.core.errors import ApplicationError
from app.schemas.knowledge import KnowledgeVersionDiff
from app.schemas.knowledge_editing import (
    DraftCollaboratorsInput,
    DraftEpochInput,
    DraftFreezeInput,
    DraftInput,
    DraftList,
    DraftRebaseInput,
    DraftView,
    EditorSession,
    OfficeComparison,
)
from app.services.knowledge_editing import KnowledgeEditingService

router = APIRouter(prefix="/api", tags=["知识库在线编辑"])


def service(request: Request) -> KnowledgeEditingService:
    """复用应用中已配置的知识库资源。"""
    return KnowledgeEditingService(knowledge_service(request))


@router.get("/knowledge-bases/{kb_id}/drafts")
async def list_drafts(kb_id: UUID, request: Request, scope: ScopeDependency) -> DraftList:
    """返回调用者有权继续编辑的工作稿。"""
    return await service(request).list_drafts(scope, kb_id)


@router.post("/knowledge-bases/{kb_id}/drafts")
async def create_draft(kb_id: UUID, body: DraftInput, request: Request, scope: ScopeDependency) -> DraftView:
    """从同库版本或空白模板创建工作稿。"""
    return await service(request).create(scope, kb_id, body)


@router.post("/knowledge-bases/{kb_id}/drafts/upload")
async def upload_draft(
    kb_id: UUID, request: Request, scope: ScopeDependency, file: Annotated[UploadFile, File()],
    change_summary: Annotated[str, Form(max_length=1000)] = "",
    folder_id: Annotated[UUID | None, Form()] = None,
) -> DraftView:
    """把上传的 DOCX 或 XLSX 作为新文档工作稿。"""
    editing = service(request)
    try:
        content = await file.read(editing.max_bytes + 1)
        if len(content) > editing.max_bytes:
            raise ApplicationError("KNOWLEDGE_FILE_TOO_LARGE", "文件超过允许大小", 413)
        filename = file.filename or "在线文档.docx"
        if len(filename) > 250:
            filename = filename[:245] + filename[-5:]
        return await editing.create(
            scope, kb_id, DraftInput(name=filename, change_summary=change_summary, folder_id=folder_id),
            upload=content,
        )
    finally:
        await file.close()


@router.get("/knowledge-drafts/{draft_id}")
async def get_draft(draft_id: UUID, request: Request, scope: ScopeDependency) -> DraftView:
    """获取工作稿状态及最后成功保存时间。"""
    return await service(request).status(scope, draft_id)


@router.put("/knowledge-drafts/{draft_id}/collaborators")
async def set_collaborators(
    draft_id: UUID, body: DraftCollaboratorsInput, request: Request, scope: ScopeDependency,
) -> DraftView:
    """由工作稿负责人修改协作者。"""
    return await service(request).collaborators(scope, draft_id, body.user_ids)


@router.post("/knowledge-drafts/{draft_id}/editor-sessions")
async def create_editor_session(
    draft_id: UUID, request: Request, response: Response, scope: ScopeDependency,
) -> EditorSession:
    """在权限复核通过后签发文档编辑配置。"""
    response.headers["Cache-Control"] = "private, no-store"
    return await service(request).session(scope, draft_id)


@router.post("/knowledge-drafts/{draft_id}/freeze")
async def freeze_draft(
    draft_id: UUID, body: DraftFreezeInput, request: Request, scope: ScopeDependency,
) -> DraftView:
    """登记冻结请求，等最终保存后生成待送审版本。"""
    return await service(request).freeze(scope, draft_id, body)


@router.post("/knowledge-drafts/{draft_id}/recover")
async def recover_draft(
    draft_id: UUID, body: DraftEpochInput, request: Request, scope: ScopeDependency,
) -> DraftView:
    """从最后保存的检查点恢复工作稿。"""
    return await service(request).recover(scope, draft_id, body.epoch)


@router.post("/knowledge-drafts/{draft_id}/rebase")
async def rebase_draft(
    draft_id: UUID, body: DraftRebaseInput, request: Request, scope: ScopeDependency,
) -> DraftView:
    """由负责人确认当前现行版作为新的比较基线。"""
    return await service(request).rebase(scope, draft_id, body)


@router.post("/knowledge-documents/{document_id}/office-comparison")
async def compare_original_versions(
    document_id: UUID, against: UUID, request: Request, response: Response, scope: ScopeDependency,
) -> OfficeComparison:
    """签发两份授权 DOCX 原件的只读差异界面。"""
    response.headers["Cache-Control"] = "private, no-store"
    return await service(request).comparison(scope, document_id, against)


@router.post("/knowledge-drafts/{draft_id}/office-comparison")
async def compare_draft_checkpoint(
    draft_id: UUID, request: Request, response: Response, scope: ScopeDependency, against: UUID | None = None,
) -> OfficeComparison:
    """比较最后确认保存的工作稿与基线。"""
    response.headers["Cache-Control"] = "private, no-store"
    return await service(request).draft_comparison(scope, draft_id, against)


@router.get("/knowledge-drafts/{draft_id}/version-diff")
async def compare_saved_draft(
    draft_id: UUID, against: UUID, request: Request, response: Response, scope: ScopeDependency,
) -> KnowledgeVersionDiff:
    """查看工作稿最后保存的差异，同时复查基线原件的访问权限。"""
    response.headers["Cache-Control"] = "private, no-store"
    return await service(request).draft_version_diff(scope, draft_id, against)


@router.get("/knowledge-office/content", include_in_schema=False)
async def get_editor_content(ticket: str, request: Request, authorization: Annotated[str, Header()] = "") -> Response:
    """文档服务使用短期凭证取件，响应禁止缓存。"""
    editing = service(request)
    content, media_type = await editing.content(editing._office_required().access_ticket(ticket, authorization))
    return Response(content=content, media_type=media_type, headers={"Cache-Control": "private, no-store"})


@router.post("/knowledge-office/callback/{draft_id}/{epoch}", include_in_schema=False)
async def editor_callback(
    draft_id: UUID, epoch: int, request: Request, authorization: Annotated[str, Header()] = "",
) -> dict[str, int]:
    """根据带签名的回调事件处理保存并返回文档服务要求的结果。"""
    editing = service(request)
    event = editing._office_required().callback(authorization)
    try:
        await editing.callback(draft_id, epoch, event)
    except ApplicationError:
        # 文档服务只接受 error 状态来判断是否已完成持久化。
        return {"error": 1}
    return {"error": 0}
