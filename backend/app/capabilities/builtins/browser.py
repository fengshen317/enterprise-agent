"""将用户主动引用的浏览器只读结果接入普通问答。"""

from uuid import UUID

from pydantic import BaseModel, Field

from app.capabilities.spec import ToolContext, ToolSpec
from app.core.config import Settings
from app.services.browser_read import browser_result


class BrowserResultArgs(BaseModel):
    """每次只读取当前用户在对话中主动引用的既有结果。"""

    result_id: UUID = Field(description="用户在本轮明确提供的浏览器结果编号")


async def _read_result(context: ToolContext, arguments: BaseModel) -> object:
    """取得与当前账号、工作空间匹配的结果。"""
    assert isinstance(arguments, BrowserResultArgs)
    result = await browser_result(context.factory, context.scope, arguments.result_id)
    return result.model_dump(mode="json")


def _audit(arguments: BaseModel, result: object) -> dict[str, object]:
    """时间线只显示来源和行数，不归档原始单元格。"""
    if not isinstance(result, dict):
        return {}
    rows = result.get("rows")
    return {
        "url": result.get("url"), "mode": result.get("mode"),
        "row_count": len(rows) if isinstance(rows, list) else 0,
    }


def browser_read_spec(settings: Settings) -> ToolSpec:
    """只有已安装试点的部署才向 Agent 提供引用工具。"""
    return ToolSpec(
        key="read_browser_result", version=1, display_name="读取浏览器结果",
        description="只有用户明确带入浏览器结果编号时使用，读取自己已授权提取的网页字段，不控制浏览器。",
        args_model=BrowserResultArgs, risk="read", approval="never", timeout_seconds=settings.tool_timeout_seconds,
        quota_per_run=3, handler=_read_result, audit=_audit, child_allowed=False,
    )
