"""启动单独的知识库解析与索引进程。"""

import asyncio
import logging

from app.core.config import Settings
from app.core.database import Database
from app.services.knowledge_native import NativeKnowledge


async def main() -> None:
    """与 API 使用相同的持久化任务和内网服务配置。"""
    logging.basicConfig(level=logging.INFO)
    settings = Settings()
    if not settings.knowledge_enabled or not settings.knowledge_native_enabled:
        raise SystemExit("启动知识库处理进程前请启用原生知识库")
    database = Database(settings)
    try:
        worker = NativeKnowledge.configured(database.session_factory, settings)
        try:
            await worker.work_forever()
        finally:
            await worker.aclose()
    finally:
        await database.close()


if __name__ == "__main__":
    asyncio.run(main())
