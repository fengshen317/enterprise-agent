"""预约发行的可重启后台执行循环。"""

import asyncio
import logging

from sqlalchemy.exc import SQLAlchemyError

from app.services.document_control import DocumentControlService

logger = logging.getLogger(__name__)
POLL_SECONDS = 5.0
RETRY_SECONDS = 30.0


class DocumentControlRuntime:
    """轮询数据库中的到期发行任务，所有业务快照均由服务端持久化。"""

    def __init__(self, service: DocumentControlService) -> None:
        """绑定文控服务，不在后台循环中持有共享数据库会话。"""
        self.service = service
        self.worker: asyncio.Task[None] | None = None
        self.closing = False

    async def start(self) -> None:
        """应用运行时启动发行轮询。"""
        if self.worker is None:
            self.worker = asyncio.create_task(self._run())

    async def _run(self) -> None:
        """多个应用副本可并行轮询，由行锁和过期租约避免重复发行。"""
        while not self.closing:
            try:
                processed = await self.service.run_due_release_once()
                if not processed:
                    await asyncio.sleep(POLL_SECONDS)
            except asyncio.CancelledError:
                return
            except SQLAlchemyError as exc:
                logger.warning("document_control_scheduler_unavailable", extra={"error_type": type(exc).__name__})
                await asyncio.sleep(RETRY_SECONDS)

    async def close(self) -> None:
        """停止轮询；已持久化的预约由下一进程接续。"""
        self.closing = True
        if self.worker is not None:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
            self.worker = None
