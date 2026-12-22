"""受控文档的审批、发行与签收接口。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request, Response

from app.api.auth import ScopeDependency
from app.api.knowledge import service as knowledge_service
from app.schemas.document_control import (
    DocumentControlAcknowledgment,
    DocumentControlActivityView,
    DocumentControlDecision,
    DocumentControlEventView,
    DocumentControlInbox,
    DocumentControlReassignment,
    DocumentControlRelease,
    DocumentControlReminderCreate,
    DocumentControlResend,
    DocumentControlSettings,
    DocumentControlSettingsUpdate,
    DocumentControlSubmit,
    DocumentControlWaiver,
    DocumentControlWorkflow,
    DocumentTimelineEntry,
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


@router.put("/libraries/{kb_id}/settings", response_model=DocumentControlSettings)
async def update_library_settings(
    kb_id: UUID,
    body: DocumentControlSettingsUpdate,
    request: Request,
    scope: ScopeDependency,
) -> DocumentControlSettings:
    """知识库管理员更新流程模板，已送审实例稍后固定自己的快照。"""
    return await service(request).set_settings(scope, kb_id, body)


@router.get("/libraries/{kb_id}/timeline/{document_id}")
async def get_document_timeline(
    kb_id: UUID, document_id: UUID, request: Request, scope: ScopeDependency,
) -> list[DocumentTimelineEntry]:
    """按版本读取当前用户有权查看的流转历史。"""
    return await service(request).document_timeline(scope, kb_id, document_id)


@router.get("/libraries/{kb_id}/events", response_model=list[DocumentControlEventView])
async def get_library_events(
    kb_id: UUID,
    request: Request,
    scope: ScopeDependency,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[DocumentControlEventView]:
    """分页读取单库真实文控操作日志。"""
    return await service(request).library_events(scope, kb_id, offset, limit)


@router.get("/libraries/{kb_id}/activity", response_model=list[DocumentControlActivityView])
async def get_library_activity(
    kb_id: UUID,
    request: Request,
    scope: ScopeDependency,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[DocumentControlActivityView]:
    """管理者分页查看文控、授权及索引时间线。"""
    return await service(request).library_activity(scope, kb_id, offset, limit)


@router.get("/inbox", response_model=DocumentControlInbox)
async def get_inbox(request: Request, scope: ScopeDependency) -> DocumentControlInbox:
    """查询当前空间内本人的文控任务。"""
    return await service(request).inbox(scope)


@router.post("/documents/{document_id}/reminders", status_code=204)
async def remind_document_reviewer(
    document_id: UUID,
    body: DocumentControlReminderCreate,
    request: Request,
    scope: ScopeDependency,
) -> Response:
    """催办当前审批节点中的一位处理人。"""
    await service(request).remind(scope, document_id, body.task_id, body.reason)
    return Response(status_code=204)


@router.post("/reminders/{reminder_id}/read", status_code=204)
async def mark_document_control_reminder_read(
    reminder_id: UUID,
    request: Request,
    scope: ScopeDependency,
) -> Response:
    """将当前用户收到的催办标为已读。"""
    await service(request).mark_reminder_read(scope, reminder_id)
    return Response(status_code=204)


@router.post("/documents/{document_id}/submit", status_code=204)
async def submit_document(
    document_id: UUID,
    body: DocumentControlSubmit,
    request: Request,
    scope: ScopeDependency,
    idempotency_key: Annotated[UUID | None, Header()] = None,
) -> Response:
    """管理者指定审核人并发起审核。"""
    await service(request).submit(scope, document_id, body.reviewer_id, idempotency_key=idempotency_key)
    return Response(status_code=204)


@router.post("/documents/{document_id}/decide", status_code=204)
async def decide_document(
    document_id: UUID,
    body: DocumentControlDecision,
    request: Request,
    scope: ScopeDependency,
) -> Response:
    """指定审核人批准或退回版本。"""
    await service(request).decide(scope, document_id, body.decision, body.comment, body.expected_state_version)
    return Response(status_code=204)


@router.post("/documents/{document_id}/tasks/{task_id}/reassign", status_code=204)
async def reassign_document_task(
    document_id: UUID,
    task_id: UUID,
    body: DocumentControlReassignment,
    request: Request,
    scope: ScopeDependency,
) -> Response:
    """知识库管理员改派失效审批待办，并留下原因与状态版本。"""
    await service(request).reassign(
        scope,
        document_id,
        task_id,
        body.assignee_id,
        body.reason,
        body.expected_state_version,
    )
    return Response(status_code=204)


@router.post("/documents/{document_id}/release", status_code=204)
async def release_document(
    document_id: UUID,
    body: DocumentControlRelease,
    request: Request,
    scope: ScopeDependency,
    idempotency_key: Annotated[UUID | None, Header()] = None,
) -> Response:
    """管理者发布已批准版本并指定收件人。"""
    await service(request).release(
        scope, document_id, body.recipient_ids, body.scheduled_at, idempotency_key=idempotency_key,
    )
    return Response(status_code=204)


@router.post("/issues/{issue_id}/acknowledge", status_code=204)
async def acknowledge_issue(
    issue_id: UUID,
    body: DocumentControlAcknowledgment,
    request: Request,
    scope: ScopeDependency,
) -> Response:
    """从会话取得身份并签收分配给本人的现行发行。"""
    await service(request).acknowledge(scope, issue_id)
    return Response(status_code=204)


@router.post("/documents/{document_id}/resend", status_code=204)
async def resend_document(
    document_id: UUID,
    body: DocumentControlResend,
    request: Request,
    scope: ScopeDependency,
) -> Response:
    """创建新的补发批次，不改变原有签收名单。"""
    await service(request).resend(scope, document_id, body.recipient_ids, body.reason)
    return Response(status_code=204)


@router.post("/issues/{issue_id}/waive", status_code=204)
async def waive_issue_receipt(
    issue_id: UUID,
    body: DocumentControlWaiver,
    request: Request,
    scope: ScopeDependency,
) -> Response:
    """按原因免除一位收件人的签收义务。"""
    await service(request).waive_receipt(scope, issue_id, body.user_id, body.reason)
    return Response(status_code=204)
