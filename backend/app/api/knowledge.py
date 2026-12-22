"""知识库与文档管理接口，权限始终由服务端绑定。"""

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from time import monotonic
from typing import Annotated, cast
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, File, Form, Header, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import ValidationError
from starlette.types import Receive, Scope, Send

from app.api.auth import ScopeDependency
from app.core.errors import ApplicationError
from app.schemas.knowledge import (
    DocumentOperationView,
    DocumentParseInput,
    DocumentReaders,
    KnowledgeAccessMember,
    KnowledgeBaseInput,
    KnowledgeBaseView,
    KnowledgeChunkItem,
    KnowledgeChunkPage,
    KnowledgeDocumentBatchFolder,
    KnowledgeDocumentFolder,
    KnowledgeDocumentPage,
    KnowledgeDocumentVersionView,
    KnowledgeDocumentView,
    KnowledgeEmbeddingOption,
    KnowledgeEmbeddingOptions,
    KnowledgeFolderInput,
    KnowledgeFolderRename,
    KnowledgeFolderView,
    KnowledgeLibraryPermissions,
    KnowledgeLibraryPermissionsView,
    KnowledgeOnlineEditing,
    KnowledgePermissionGroupInput,
    KnowledgePermissionGroupView,
    KnowledgePermissionSubjects,
    KnowledgeRetrievalSettings,
    KnowledgeVectorRebuildRequest,
    KnowledgeVectorRebuildView,
    KnowledgeVersionActivation,
    KnowledgeVersionDiff,
    KnowledgeVisualProfileChoices,
    NativeParseSettings,
    RetrievalTestInput,
    RetrievalTestResult,
)
from app.schemas.model_profiles import EnterpriseModelOption
from app.services.config_service import ConfigService
from app.services.image_understanding import ImagePolicy, Transcription, preview_image
from app.services.knowledge import KnowledgeService
from app.services.knowledge_figures import retrieval_positions
from app.services.knowledge_objects import KnowledgeObjectRangeError, KnowledgeObjectRead
from app.services.knowledge_parsing import KnowledgeParsingError, decode_document_text, preview_word_blocks
from app.services.knowledge_review_batch import ReviewSession
from app.services.knowledge_text import reading_override
from app.services.ragflow_models import RagflowModelService


class DocumentStreamResponse(StreamingResponse):
    """在响应头发送或正文传输中断时释放已打开的对象流。"""

    close_file: Callable[[], Awaitable[None]]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """与 ASGI 文件响应共享一个确定的释放点。"""
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.close_file()

router = APIRouter(prefix="/api", tags=["知识库"])
_PREVIEW_REVIEW_SECONDS = 180


@router.get("/knowledge-permission-subjects", response_model=KnowledgePermissionSubjects)
async def knowledge_permission_subjects(request: Request, scope: ScopeDependency) -> KnowledgePermissionSubjects:
    """返回新建库时可选的工作空间成员与成员组。"""
    return await service(request).permission_directory(scope)


@router.get("/knowledge/embedding-options", response_model=KnowledgeEmbeddingOptions)
async def knowledge_embedding_options(request: Request, scope: ScopeDependency) -> KnowledgeEmbeddingOptions:
    """给有权限建库的成员展示可选模型标识，不返回端点地址或凭据。"""
    knowledge = service(request)
    async with knowledge.factory() as session:
        await knowledge._role(session, scope)
    settings = await request.app.state.embedding_profiles.view()
    options = [
        KnowledgeEmbeddingOption(
            model=profile.model,
            revision=profile.revision,
            dimensions=profile.dimensions,
            is_default=(profile.model, profile.revision) == (settings.active.model, settings.active.revision),
        )
        for profile in settings.profiles
        if profile.model and profile.revision and profile.dimensions > 0 and profile.available_to_members
    ]
    active_is_available = any(
        option.model == settings.active.model and option.revision == settings.active.revision for option in options
    )
    if not active_is_available and settings.active.model and settings.active.revision:
        options.insert(0, KnowledgeEmbeddingOption(
            model=settings.active.model,
            revision=settings.active.revision,
            dimensions=settings.active.dimensions,
            is_default=True,
        ))
    return KnowledgeEmbeddingOptions(
        profiles=options,
        default_model=settings.active.model,
        default_revision=settings.active.revision,
    )


@router.get("/knowledge/visual-options", response_model=KnowledgeVisualProfileChoices)
async def knowledge_visual_options(request: Request, scope: ScopeDependency) -> KnowledgeVisualProfileChoices:
    """给空间成员返回可选视觉档案标识，不返回服务地址。"""
    return await service(request).visual_profile_choices(scope)


@router.get("/knowledge/answer-model-options", response_model=list[EnterpriseModelOption])
async def knowledge_answer_model_options(request: Request, scope: ScopeDependency) -> list[EnterpriseModelOption]:
    """只向已登录空间成员提供管理员开放的知识库模型档案标识。"""
    knowledge = service(request)
    async with knowledge.factory() as session:
        await knowledge._role(session, scope)
    config_service = cast(ConfigService, request.app.state.config_service)
    return await config_service.list_open_enterprise_models(include_rerank=True)


@router.post("/knowledge-permission-groups", response_model=KnowledgePermissionGroupView, status_code=201)
async def create_permission_group(
    body: KnowledgePermissionGroupInput, request: Request, scope: ScopeDependency,
) -> KnowledgePermissionGroupView:
    """建立部门或项目成员组。"""
    return await service(request).save_permission_group(scope, body)


@router.patch("/knowledge-permission-groups/{group_id}", response_model=KnowledgePermissionGroupView)
async def update_permission_group(
    group_id: UUID, body: KnowledgePermissionGroupInput, request: Request, scope: ScopeDependency,
) -> KnowledgePermissionGroupView:
    """更新已有组的名称、分类与成员。"""
    return await service(request).save_permission_group(scope, body, group_id)


@router.get("/knowledge-bases/{kb_id}/permissions", response_model=KnowledgeLibraryPermissionsView)
async def library_permissions(kb_id: UUID, request: Request, scope: ScopeDependency) -> KnowledgeLibraryPermissionsView:
    """读取授权范围、个人和组角色。"""
    return await service(request).permissions(scope, kb_id)


@router.patch("/knowledge-bases/{kb_id}/permissions", response_model=KnowledgeLibraryPermissionsView)
async def update_library_permissions(
    kb_id: UUID, body: KnowledgeLibraryPermissions, request: Request, scope: ScopeDependency,
) -> KnowledgeLibraryPermissionsView:
    """以客户端读取过的修订号更新完整策略。"""
    return await service(request).permissions(scope, kb_id, body)


@router.put("/knowledge-bases/{kb_id}/online-editing", status_code=204)
async def set_library_online_editing(
    kb_id: UUID, body: KnowledgeOnlineEditing, request: Request, scope: ScopeDependency,
) -> None:
    """在当前库中开放或暂停新的在线写会话。"""
    await service(request).set_online_editing(scope, kb_id, body.enabled)
INLINE_MIME = {"application/pdf", "image/png", "image/jpeg", "image/gif", "image/webp", "text/plain"}


def service(request: Request) -> KnowledgeService:
    """获取应用知识库服务。

    Args:
        request: 当前请求。

    Returns:
        知识库服务。

    Raises:
        ApplicationError: 知识库功能未启用。
    """
    executor: KnowledgeService | None = request.app.state.knowledge_service
    if executor is None:
        raise ApplicationError("KNOWLEDGE_DISABLED", "知识库功能未启用", 503)
    return executor


@router.get("/knowledge-bases", response_model=list[KnowledgeBaseView])
async def list_knowledge_bases(
    request: Request,
    scope: ScopeDependency,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[KnowledgeBaseView]:
    """列出当前用户可读的知识库。

    Args:
        request: 当前请求。
        scope: 已验证用户和空间。
        offset: 分页偏移。
        limit: 页面大小。

    Returns:
        空间知识库与自己的私有知识库。
    """
    return await service(request).list_bases(scope, offset, limit)


@router.post("/knowledge-bases", response_model=KnowledgeBaseView, status_code=201)
async def create_knowledge_base(
    body: KnowledgeBaseInput, request: Request, scope: ScopeDependency
) -> KnowledgeBaseView:
    """创建知识库并创建对应 RAGFlow dataset。

    Args:
        body: 知识库输入。
        request: 当前请求。
        scope: 已验证用户和空间。

    Returns:
        已就绪的知识库。
    """
    executor = service(request)
    if request.app.state.ragflow_managed and not (body.embedding_model or executor.settings.ragflow_embedding_model):
        models: RagflowModelService | None = request.app.state.ragflow_model_service
        if models is not None and (await models.status()).state == "needs_model":
            raise ApplicationError("KNOWLEDGE_EMBEDDING_REQUIRED", "请让系统管理员先配置知识库 Embedding 模型", 409)
    return await executor.create(scope, body)


@router.get("/knowledge-bases/{kb_id}", response_model=KnowledgeBaseView)
async def get_knowledge_base(kb_id: UUID, request: Request, scope: ScopeDependency) -> KnowledgeBaseView:
    """读取知识库详情。

    Args:
        kb_id: 知识库标识。
        request: 当前请求。
        scope: 已验证用户和空间。

    Returns:
        知识库公开视图。
    """
    return await service(request).get(scope, kb_id)


@router.get("/knowledge-bases/{kb_id}/folders", response_model=list[KnowledgeFolderView])
async def list_folders(kb_id: UUID, request: Request, scope: ScopeDependency) -> list[KnowledgeFolderView]:
    """列出当前库可见的目录结构。"""
    return await service(request).list_folders(scope, kb_id)


@router.post("/knowledge-bases/{kb_id}/folders", response_model=KnowledgeFolderView, status_code=201)
async def create_folder(
    kb_id: UUID, body: KnowledgeFolderInput, request: Request, scope: ScopeDependency,
) -> KnowledgeFolderView:
    """在受控库内创建目录。"""
    return await service(request).create_folder(scope, kb_id, body)


@router.patch("/knowledge-bases/{kb_id}/folders/{folder_id}", response_model=KnowledgeFolderView)
async def rename_folder(
    kb_id: UUID, folder_id: UUID, body: KnowledgeFolderRename, request: Request, scope: ScopeDependency,
) -> KnowledgeFolderView:
    """重命名目录。"""
    return await service(request).rename_folder(scope, kb_id, folder_id, body.name)


@router.delete("/knowledge-bases/{kb_id}/folders/{folder_id}", status_code=204)
async def delete_folder(kb_id: UUID, folder_id: UUID, request: Request, scope: ScopeDependency) -> Response:
    """删除空目录。"""
    await service(request).delete_folder(scope, kb_id, folder_id)
    return Response(status_code=204)


@router.post("/knowledge-bases/{kb_id}", response_model=KnowledgeBaseView)
async def update_knowledge_base(
    kb_id: UUID, body: KnowledgeBaseInput, request: Request, scope: ScopeDependency
) -> KnowledgeBaseView:
    """完整更新知识库与解析设置。

    Args:
        kb_id: 知识库标识。
        body: 知识库输入。
        request: 当前请求。
        scope: 已验证用户和空间。

    Returns:
        更新后的知识库。
    """
    return await service(request).update(scope, kb_id, body)


@router.patch("/knowledge-bases/{kb_id}/retrieval-settings", response_model=KnowledgeBaseView)
async def update_retrieval_settings(
    kb_id: UUID, body: KnowledgeRetrievalSettings, request: Request, scope: ScopeDependency,
) -> KnowledgeBaseView:
    """管理者保存单库检索默认值。"""
    return await service(request).set_retrieval_settings(scope, kb_id, body)


@router.post("/knowledge-bases/{kb_id}/document-preview")
async def document_preview(
    kb_id: UUID, request: Request, response: Response, scope: ScopeDependency,
    file: UploadFile, policy: Annotated[str, Form()], include_source: Annotated[bool, Form()] = False,
) -> list[KnowledgeChunkItem]:
    """管理者按表单设置试读整份文件，不写入对象存储、版本或索引。"""
    response.headers["Cache-Control"] = "no-store"
    knowledge = service(request)
    async with knowledge.factory() as session:
        kb = await knowledge._kb(session, scope, kb_id)
        await knowledge.require_library_action(session, scope, kb, "manage")
        if kb.backend != "native" or kb.status != "ready":
            raise ApplicationError("KNOWLEDGE_NOT_READY", "仅支持就绪的原生库", 409)
    try:
        settings = NativeParseSettings.model_validate_json(policy)
    except ValidationError as exc:
        raise ApplicationError("INVALID_PARSE_SETTINGS", "请检查分块和图片参数", 422) from exc
    filename = file.filename or ""
    text_only = Path(filename).suffix.lower() == ".txt"
    if not text_only and Path(filename).suffix.lower() not in {".pdf", ".docx"}:
        raise ApplicationError("INVALID_PREVIEW_TYPE", "试解析支持 PDF、DOCX 和 TXT", 422)
    limit = min(knowledge.settings.knowledge_max_file_bytes, 20 * 1024 * 1024)
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise ApplicationError("PREVIEW_TOO_LARGE", "文件超过试解析上限", 413)
    native = knowledge._native_service()
    url = None
    image = settings.image_policy if settings.visual_parse_enabled and not text_only else None
    local_layout = settings.chunk_options and settings.chunk_options.skip_layout_service(
        bool(image and image.mode == "deep")
    )
    if not text_only and settings.visual_parse_enabled and not local_layout:
        profiles = await native.visual_profiles.view()
        selected = settings.visual_profile_id or profiles.active_profile_id
        if selected and any(p.id == selected and p.profile.enabled for p in profiles.profiles):
            url, _, _ = await native.visual_profiles.resolve(selected)
        elif settings.visual_profile_id:
            raise ApplicationError("INVALID_VISUAL_MODEL", "视觉解析档案不可用", 422)
    reviews = None
    if image and image.mode == "precise":
        # 使用正式候选规则，预览不持久化断点并限制新批次的启动时间。
        reviews = ReviewSession(deadline=monotonic() + _PREVIEW_REVIEW_SECONDS)
    if image and image.mode != "basic":
        config: ConfigService = request.app.state.config_service
        catalog = await config.capabilities()
        image.resolve_defaults(catalog.defaults)
        if not image.ocr and not image.vision and not image.multimodal:
            raise ApplicationError("INVALID_IMAGE_MODEL", "请先选择可用模型", 422)
        for role, target in (("ocr", image.ocr), ("vision", image.vision), ("multimodal", image.multimodal)):
            if target and not any(p.id == target and role in p.roles for p in catalog.options):
                raise ApplicationError("INVALID_IMAGE_MODEL", "模型用途不匹配或不可用", 422)
    try:
        chunks = await native.parse_content(
            data, filename, settings.max_chunk_characters, settings.long_span_overlap_characters,
            settings.structure_enabled, settings.parent_characters, url, image, reviews=reviews,
            chunk_options=settings.chunk_options,
        )
    except KnowledgeParsingError as exc:
        raise ApplicationError("KNOWLEDGE_PARSE_FAILED", str(exc)[:500], 422) from exc
    if include_source:
        # 仅响应主动要求原文对照的管理员，缩略图已在提取时限制单图与总量。
        for chunk in chunks:
            for pos in chunk.positions:
                if isinstance(pos, dict) and pos.get("figure_jpeg"):
                    pos["preview_jpeg"] = pos["figure_jpeg"]
    if include_source and chunks and chunks[0].positions:
        first = chunks[0].positions[0]
        if isinstance(first, dict) and text_only:
            # 浏览器默认按 UTF-8 解码，需与实际分块时识别的原件编码一致。
            first["text_source"] = await asyncio.to_thread(decode_document_text, data)
        elif isinstance(first, dict) and filename.lower().endswith(".docx"):
            first["word_source"] = await asyncio.to_thread(preview_word_blocks, data)
    return [KnowledgeChunkItem(content=c.text, ordinal=i, char_count=len(c.text),
                               reading_content=reading_override(c.text, c.positions),
                               positions=retrieval_positions(c.positions))
            for i, c in enumerate(chunks)]


@router.post("/knowledge-bases/{kb_id}/image-preview")
async def image_preview(
    kb_id: UUID, request: Request, response: Response, scope: ScopeDependency,
    image: UploadFile, policy: Annotated[str, Form()], role: Annotated[str, Form()],
) -> Transcription:
    """库管理员可在保存策略前试用选定企业模型，不修改已发布版本。"""
    response.headers["Cache-Control"] = "no-store"
    knowledge = service(request)
    async with knowledge.factory() as session:
        kb = await knowledge._kb(session, scope, kb_id)
        await knowledge.require_library_action(session, scope, kb, "manage")
    try:
        settings = ImagePolicy.model_validate_json(policy)
    except ValidationError as exc:
        raise ApplicationError("INVALID_IMAGE_POLICY", "解析参数不正确", 422) from exc
    if role not in ("ocr", "vision", "multimodal") or settings.mode == "basic":
        raise ApplicationError("INVALID_IMAGE_POLICY", "请选择 OCR 或视觉解析", 422)
    config: ConfigService = request.app.state.config_service
    identifier = {"ocr": settings.ocr, "vision": settings.vision, "multimodal": settings.multimodal}[role]
    if not identifier:
        raise ApplicationError("INVALID_IMAGE_MODEL", "请选择有效的企业模型", 422)
    model = await config.image_connection(identifier, role)
    limit = 5 * 1024 * 1024
    content = await image.read(limit + 1)
    if len(content) > limit:
        raise ApplicationError("IMAGE_TOO_LARGE", "预览图片不能超过 5 MB", 413)
    return await asyncio.to_thread(preview_image, content, settings, model)


@router.patch("/knowledge-bases/{kb_id}/native-parse-settings", response_model=KnowledgeBaseView)
async def update_native_parse_settings(
    kb_id: UUID, body: NativeParseSettings, request: Request, scope: ScopeDependency,
) -> KnowledgeBaseView:
    """管理者配置后续原生索引运行的真实分块参数。"""
    return await service(request).set_native_parse_settings(scope, kb_id, body)


@router.post("/knowledge-bases/{kb_id}/vector-rebuild", response_model=KnowledgeVectorRebuildView, status_code=202)
async def start_vector_rebuild(
    kb_id: UUID, body: KnowledgeVectorRebuildRequest, request: Request, scope: ScopeDependency,
) -> KnowledgeVectorRebuildView:
    """创建候选模型索引任务；旧索引保持服务直到全库校验后原子切换。"""
    return await service(request).start_vector_rebuild(scope, kb_id, body)


@router.get("/knowledge-bases/{kb_id}/vector-rebuild", response_model=KnowledgeVectorRebuildView | None)
async def get_vector_rebuild(
    kb_id: UUID, request: Request, scope: ScopeDependency,
) -> KnowledgeVectorRebuildView | None:
    """读取知识库最近一次向量模型重建进度。"""
    return await service(request).get_vector_rebuild(scope, kb_id)


@router.patch("/knowledge-bases/{kb_id}/documents/batch-folder")
async def batch_move_document_folder(
    kb_id: UUID, body: KnowledgeDocumentBatchFolder, request: Request, scope: ScopeDependency,
) -> dict[str, int]:
    """原子移动所选逻辑文件。"""
    return {"moved": await service(request).move_documents_folder(scope, kb_id, body)}


@router.post("/knowledge-bases/{kb_id}/delete", status_code=204)
async def delete_knowledge_base(kb_id: UUID, request: Request, scope: ScopeDependency) -> Response:
    """删除知识库及其 RAGFlow dataset。

    Args:
        kb_id: 知识库标识。
        request: 当前请求。
        scope: 已验证用户和空间。

    Returns:
        空响应。
    """
    await service(request).delete(scope, kb_id)
    return Response(status_code=204)


@router.post("/knowledge-bases/{kb_id}/retrieval-test", response_model=RetrievalTestResult)
async def retrieval_test(
    kb_id: UUID, body: RetrievalTestInput, request: Request, scope: ScopeDependency, shadow: bool = False,
) -> RetrievalTestResult:
    """在详情页直接测试检索召回，不经过 Agent 工具。"""
    return await service(request).search_test(scope, kb_id, body, shadow=shadow)


@router.post("/knowledge-bases/{kb_id}/reparse-documents", response_model=list[KnowledgeDocumentView])
async def reparse_documents(kb_id: UUID, request: Request, scope: ScopeDependency) -> list[KnowledgeDocumentView]:
    """把知识库当前配置批量应用到已有文档并重新解析。"""
    return await service(request).reparse_all(scope, kb_id)


@router.post("/knowledge-bases/{kb_id}/documents", response_model=KnowledgeDocumentView, status_code=201)
async def upload_document(
    kb_id: UUID,
    request: Request,
    scope: ScopeDependency,
    file: Annotated[UploadFile, File(description="待上传文档")],
    readers: Annotated[str | None, Form(max_length=4000)] = None,
    folder_id: Annotated[UUID | None, Form()] = None,
    idempotency_key: Annotated[str | None, Header(max_length=100)] = None,
) -> KnowledgeDocumentView:
    """上传文件，随后写入解析配置并触发解析。

    Args:
        kb_id: 知识库标识。
        request: 当前请求。
        scope: 已验证用户和空间。
        file: multipart 文件。
        readers: 压缩成 JSON 的可选完整授权名单。

    Returns:
        进入解析状态的文档。
    """
    executor = service(request)
    if readers is None and "readers" in await request.form():
        raise ApplicationError("DOCUMENT_READERS_INVALID", "文档授权名单不能为空", 422)
    try:
        access = DocumentReaders.model_validate_json(readers) if readers is not None else None
    except ValidationError as exc:
        raise ApplicationError("DOCUMENT_READERS_INVALID", "文档授权名单格式无效", 422) from exc
    content = await file.read(executor.settings.knowledge_max_file_bytes + 1)
    filename = Path(file.filename or "未命名文档").name
    return await executor.upload(
        scope,
        kb_id,
        filename,
        content,
        file.content_type or "application/octet-stream",
        access,
        folder_id=folder_id,
        idempotency_key=idempotency_key,
    )


@router.get("/knowledge-bases/{kb_id}/documents", response_model=list[KnowledgeDocumentView])
async def list_documents(kb_id: UUID, request: Request, scope: ScopeDependency) -> list[KnowledgeDocumentView]:
    """列出知识库文档并刷新解析状态。

    Args:
        kb_id: 知识库标识。
        request: 当前请求。
        scope: 已验证用户和空间。

    Returns:
        文档列表。
    """
    return await service(request).list_documents(scope, kb_id)


@router.get("/knowledge-bases/{kb_id}/documents/page", response_model=KnowledgeDocumentPage)
async def list_document_page(
    kb_id: UUID, request: Request, scope: ScopeDependency,
    q: Annotated[str, Query(max_length=255)] = "",
    file_type: Annotated[str, Query(max_length=255)] = "",
    status: Annotated[str, Query(max_length=20)] = "",
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    refresh: bool = False,
) -> KnowledgeDocumentPage:
    """分页列出有权读取的当前文档并返回筛选项。"""
    return await service(request).list_document_page(scope, kb_id, q, file_type, status, offset, limit, refresh)


@router.get("/knowledge-bases/{kb_id}/access-members", response_model=list[KnowledgeAccessMember])
async def list_access_members(
    kb_id: UUID, request: Request, scope: ScopeDependency,
    q: Annotated[str, Query(max_length=100)] = "",
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> list[KnowledgeAccessMember]:
    """列出知识库管理员可授权的成员。"""
    return await service(request).list_access_members(scope, kb_id, q, offset, limit)


@router.get("/knowledge-documents/{document_id}/readers", response_model=DocumentReaders)
async def get_document_readers(document_id: UUID, request: Request, scope: ScopeDependency) -> DocumentReaders:
    """读取受限文档的授权名单。"""
    return await service(request).document_readers(scope, document_id)


@router.post("/knowledge-documents/{document_id}/readers", response_model=DocumentReaders)
async def set_document_readers(
    document_id: UUID, body: DocumentReaders, request: Request, scope: ScopeDependency
) -> DocumentReaders:
    """替换指定受限文档的读者名单。"""
    return await service(request).document_readers(scope, document_id, body)


@router.get("/knowledge-documents/{document_id}", response_model=KnowledgeDocumentView)
async def get_document(document_id: UUID, request: Request, scope: ScopeDependency) -> KnowledgeDocumentView:
    """读取文档公开状态。

    Args:
        document_id: 文档标识。
        request: 当前请求。
        scope: 已验证用户和空间。

    Returns:
        文档公开视图。
    """
    return await service(request).get_document(scope, document_id)


@router.patch("/knowledge-documents/{document_id}/folder", response_model=KnowledgeDocumentView)
async def move_document_folder(
    document_id: UUID, body: KnowledgeDocumentFolder, request: Request, scope: ScopeDependency,
) -> KnowledgeDocumentView:
    """把同一文件的全部版本移动到一个目录。"""
    return await service(request).move_document_folder(scope, document_id, body.folder_id)


@router.head("/knowledge-documents/{document_id}/file")
@router.get("/knowledge-documents/{document_id}/file")
async def download_document_file(
    document_id: UUID, request: Request, scope: ScopeDependency, download: bool = False, preview: bool = False
) -> Response:
    """鉴权后流式代理原文件，支持浏览器内联预览或下载。"""
    try:
        byte_range = request.headers.get("range") if request.method == "GET" else None
        original = await service(request).open_document_file(scope, document_id, byte_range, preview=preview)
    except KnowledgeObjectRangeError as exc:
        return Response(status_code=416, headers={"Content-Range": f"bytes */{exc.size}", "Cache-Control": "no-store"})
    mime = original.view.mime.split(";")[0].strip().lower()
    inline = mime in INLINE_MIME or mime == "text/markdown"
    if mime == "text/markdown":
        mime = "text/plain"
    elif not inline:
        mime = "application/octet-stream"
    disposition = "inline" if inline and not download else "attachment"
    headers = {
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(original.view.name)}",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    }
    if mime == "text/plain":
        # 文本预览不需要脚本能力；HTML/SVG 已强制下载，这里只做最小加固。
        headers["Content-Security-Policy"] = "sandbox"
    if original.file.content_length is not None:
        headers["Content-Length"] = str(original.file.content_length)
    if original.supports_ranges:
        headers["Accept-Ranges"] = "bytes"
    if original.content_range is not None:
        headers["Content-Range"] = original.content_range
    close_file = original.file.close if isinstance(original.file, KnowledgeObjectRead) else original.file.aclose
    if request.method == "HEAD":
        await close_file()
        return Response(media_type=mime, headers=headers)
    response = DocumentStreamResponse(
        original.file.stream(), status_code=original.status_code, media_type=mime, headers=headers,
    )
    response.close_file = close_file
    return response


@router.get("/knowledge-documents/{document_id}/versions", response_model=list[KnowledgeDocumentVersionView])
async def document_versions(
    document_id: UUID, request: Request, scope: ScopeDependency,
) -> list[KnowledgeDocumentVersionView]:
    """使用当前权限列出同一逻辑文档的历史版本。"""
    return await service(request).versions(scope, document_id)


@router.post("/knowledge-documents/{document_id}/versions", response_model=KnowledgeDocumentView, status_code=201)
async def upload_document_version(
    document_id: UUID, request: Request, scope: ScopeDependency,
    file: Annotated[UploadFile, File(description="新版本文件")],
    change_summary: Annotated[str, Form(max_length=1000)] = "",
    idempotency_key: Annotated[str | None, Header(max_length=100)] = None,
) -> KnowledgeDocumentView:
    """上传草稿版本，并继续使用原文档的读取范围。"""
    executor = service(request)
    content = await file.read(executor.settings.knowledge_max_file_bytes + 1)
    return await executor.upload_version(
        scope, document_id, Path(file.filename or "未命名文档").name, content,
        file.content_type or "application/octet-stream", change_summary.strip(), idempotency_key,
    )


@router.get("/knowledge-documents/{document_id}/version-diff", response_model=KnowledgeVersionDiff)
async def document_version_diff(
    document_id: UUID, against: UUID, request: Request, scope: ScopeDependency,
) -> KnowledgeVersionDiff:
    """对比同一逻辑文档的两个获准版本。"""
    return await service(request).version_diff(scope, document_id, against)


@router.post("/knowledge-documents/{document_id}/activate-version", response_model=KnowledgeDocumentView)
async def activate_document_version(
    document_id: UUID, body: KnowledgeVersionActivation, request: Request, scope: ScopeDependency,
) -> KnowledgeDocumentView:
    """用用户审查时的当前版本作并发条件。"""
    return await service(request).activate_version(scope, document_id, body.expected_current_id)


@router.get("/knowledge-documents/{document_id}/preview-page-count", response_model=int | None)
async def document_preview_page_count(document_id: UUID, request: Request, scope: ScopeDependency) -> int | None:
    """返回获准查看的生成预览件页数。"""
    return await service(request).preview_page_count(scope, document_id)


@router.get("/knowledge-documents/{document_id}/chunks/{ordinal}/figure")
async def chunk_figure(
    document_id: UUID, ordinal: int, index_run_id: UUID, request: Request, scope: ScopeDependency,
) -> Response:
    """只返回本批次中用户仍能查看的分块原图缩略图。"""
    content = await service(request).chunk_figure(scope, document_id, index_run_id, ordinal)
    return Response(content, media_type="image/jpeg",
                    headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/knowledge-documents/{document_id}/chunks", response_model=KnowledgeChunkPage)
async def list_document_chunks(
    document_id: UUID,
    request: Request,
    scope: ScopeDependency,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    index_run_id: Annotated[UUID | None, Query()] = None,
) -> KnowledgeChunkPage:
    """读取文档只读分块列表。"""
    return await service(request).list_document_chunks(scope, document_id, offset, limit, index_run_id=index_run_id)


@router.get("/knowledge-documents/{document_id}/operations/{operation_id}")
async def document_operation(
    document_id: UUID,
    operation_id: UUID,
    request: Request,
    response: Response,
    scope: ScopeDependency,
) -> DocumentOperationView:
    """确认本人的写入是否已提交；禁止中间缓存复用未提交状态。"""
    response.headers["Cache-Control"] = "no-store"
    return await service(request).operation_status(scope, document_id, operation_id)


@router.post("/knowledge-documents/{document_id}/parse", response_model=KnowledgeDocumentView)
async def parse_document(
    document_id: UUID,
    body: DocumentParseInput,
    request: Request,
    scope: ScopeDependency,
    idempotency_key: Annotated[UUID | None, Header()] = None,
) -> KnowledgeDocumentView:
    """用可选覆盖配置重新解析文档。

    Args:
        document_id: 文档标识。
        body: 可选解析覆盖。
        idempotency_key: 同一次解析请求重试时复用的操作编号。
        request: 当前请求。
        scope: 已验证用户和空间。

    Returns:
        文档公开视图。
    """
    return await service(request).parse(
        scope, document_id, body.parser_settings, basic_once=body.basic_once, idempotency_key=idempotency_key,
    )


@router.post("/knowledge-documents/{document_id}/delete", status_code=204)
async def delete_document(document_id: UUID, request: Request, scope: ScopeDependency) -> Response:
    """删除文档及 RAGFlow 索引。

    Args:
        document_id: 文档标识。
        request: 当前请求。
        scope: 已验证用户和空间。

    Returns:
        空响应。
    """
    await service(request).delete_document(scope, document_id)
    return Response(status_code=204)
