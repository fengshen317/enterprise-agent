"""文档写入在已有库行锁内去重，回执随业务事务一起提交或回滚。"""

import hashlib
import json
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApplicationError
from app.models.knowledge import DocumentOperationKind, KnowledgeDocumentOperation
from app.schemas.auth import ResourceScope
from app.services.system_logs import current_request_id


@dataclass(frozen=True)
class DocumentWrite:
    """操作编号只在同一工作空间、用户和文档版本内有效。"""

    scope: ResourceScope
    document_id: UUID
    operation_id: UUID | None
    operation: DocumentOperationKind
    payload: dict[str, object]

    def _digest(self) -> str:
        """只保存规范化参数的摘要，避免重复存储收件人及解析配置。"""
        data = json.dumps(self.payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(data.encode()).hexdigest()

    async def replayed(self, session: AsyncSession) -> bool:
        """调用方先加锁并校验权限，避免复用回执绕过授权。"""
        if self.operation_id is None:
            return False
        previous = await session.get(
            KnowledgeDocumentOperation,
            (self.document_id, self.scope.workspace_id, self.scope.user_id, self.operation_id),
        )
        if previous is None:
            return False
        if previous.operation != self.operation or previous.payload_hash != self._digest():
            raise ApplicationError("DOCUMENT_OPERATION_CONFLICT", "操作编号已用于其他请求，请刷新后重试", 409)
        return True

    def record(self, session: AsyncSession) -> None:
        """旧客户端没有操作编号时保持原有行为。"""
        if self.operation_id is not None:
            session.add(KnowledgeDocumentOperation(
                document_id=self.document_id,
                workspace_id=self.scope.workspace_id,
                actor_id=self.scope.user_id,
                operation_id=self.operation_id,
                write_request_id=current_request_id(),
                operation=self.operation,
                payload_hash=self._digest(),
            ))
