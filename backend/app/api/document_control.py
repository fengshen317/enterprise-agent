"""受控文档的审批、发行与签收接口。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response

from app.api.auth import ScopeDependency
from app.api.knowledge import service as knowledge_service
from app.schemas.document_control import (
    DocumentControlAcknowledgment,
    DocumentControlActivityView,
    DocumentControlDecision,
    DocumentControlEventView,
    DocumentControlInbox,
    DocumentControlRelease,
    DocumentControlSubmit,
    DocumentControlWorkflow,
)
from app.services.document_control import DocumentControlService

router = APIRouter(prefix="/api/document-control", tags=["文控"])


def service(request: Request) -> DocumentControlService:
    """在当前应用知识库服务上运行文控工作流。"""
    return DocumentControlService(knowledge_service(request))


@router.get("/libraries/{kb_id}/workflow", response_model=DocumentControlWorkflow)
async def get_library_workflow(kb_id: UUID, request: Request, scope: ScopeDependency) -> DocumentControlWorkflow:
    """查询当前用户在该受控库可见的工作流。"""
    return await service(request).library_workflow(scope, kb_id)


@router.get("/libraries/{kb_id}/events", response_model=list[DocumentControlEventView])
async def get_library_events(
    kb_id: UUID, request: Request, scope: ScopeDependency,
    offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[DocumentControlEventView]:
    """分页读取单库真实文控操作日志。"""
    return await service(request).library_events(scope, kb_id, offset, limit)


@router.get("/libraries/{kb_id}/activity", response_model=list[DocumentControlActivityView])
async def get_library_activity(
    kb_id: UUID, request: Request, scope: ScopeDependency,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0, limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[DocumentControlActivityView]:
    """管理者分页查看文控、授权及索引时间线。"""
    return await service(request).library_activity(scope, kb_id, offset, limit)


@router.get("/inbox", response_model=DocumentControlInbox)
async def get_inbox(request: Request, scope: ScopeDependency) -> DocumentControlInbox:
    """查询当前空间内本人的文控任务。"""
    return await service(request).inbox(scope)


@router.post("/documents/{document_id}/submit", status_code=204)
async def submit_document(
    document_id: UUID, body: DocumentControlSubmit, request: Request, scope: ScopeDependency,
) -> Response:
    """管理者指定审核人并发起审核。"""
    await service(request).submit(scope, document_id, body.reviewer_id)
    return Response(status_code=204)


@router.post("/documents/{document_id}/decide", status_code=204)
async def decide_document(
    document_id: UUID, body: DocumentControlDecision, request: Request, scope: ScopeDependency,
) -> Response:
    """指定审核人批准或退回版本。"""
    await service(request).decide(scope, document_id, body.decision, body.comment)
    return Response(status_code=204)


@router.post("/documents/{document_id}/release", status_code=204)
async def release_document(
    document_id: UUID, body: DocumentControlRelease, request: Request, scope: ScopeDependency,
) -> Response:
    """管理者发布已批准版本并指定收件人。"""
    await service(request).release(scope, document_id, body.recipient_ids)
    return Response(status_code=204)


@router.post("/issues/{issue_id}/acknowledge", status_code=204)
async def acknowledge_issue(
    issue_id: UUID, body: DocumentControlAcknowledgment, request: Request, scope: ScopeDependency,
) -> Response:
    """从会话取得身份并签收分配给本人的现行发行。"""
    await service(request).acknowledge(scope, issue_id)
    return Response(status_code=204)
