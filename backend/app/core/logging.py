"""JSON 日志与请求关联。"""

import json
import logging
import sys
from datetime import UTC, datetime


class JsonFormatter(logging.Formatter):
    """输出可检索的结构化日志，不记录请求体和连接凭证。"""

    def format(self, record: logging.LogRecord) -> str:
        """将日志转换为 JSON。

        Args:
            record: 日志记录。

        Returns:
            JSON 字符串。
        """
        fields: dict[str, object] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        for key in ("request_id", "method", "path", "status_code", "duration_ms", "error_type", "run_id", "diagnostic"):
            if hasattr(record, key):
                fields[key] = getattr(record, key)
        return json.dumps(fields, ensure_ascii=False)


class OfficeTicketAccessFilter(logging.Filter):
    """清理 Uvicorn 访问日志中的编辑器短期取件凭证。"""

    def filter(self, record: logging.LogRecord) -> bool:
        """保留原件接口路径与状态，省略取件凭证查询字符串。"""
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
            path, _, _ = args[2].partition("?")
            if path.endswith("/api/knowledge-office/content"):
                record.args = (*args[:2], path, *args[3:])
        return True


def configure_logging(level: str) -> None:
    """配置本应用独立日志处理器，避免重复安装。

    Args:
        level: 日志级别。
    """
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("app")
    logger.handlers.clear()
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(filter_, OfficeTicketAccessFilter) for filter_ in access.filters):
        access.addFilter(OfficeTicketAccessFilter())
