"""受控库的一次性问答入口，和统一问答共用授权服务。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, StringConstraints

from app.api.auth import ScopeDependency
from app.api.knowledge import service
from app.services.controlled_answer import ControlledAnswer, answer_controlled

router = APIRouter(prefix="/api/document-control", tags=["文控问答"])


class AskInput(BaseModel):
    """仅接收当前问题，不接受历史聊天或客户端指定来源。"""

    model_config = ConfigDict(extra="forbid")
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


@router.post("/libraries/{kb_id}/ask", response_model=ControlledAnswer)
async def ask(
    kb_id: UUID, body: AskInput, request: Request, response: Response, scope: ScopeDependency,
) -> ControlledAnswer:
    """沿用独立库入口的原有契约，最终来源与统一问答共用复核。"""
    response.headers["Cache-Control"] = "private, no-store"
    return await answer_controlled(service(request), scope, body.question, [kb_id])
