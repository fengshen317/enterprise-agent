"""联网搜索工具：通过 Tavily API 搜索网页，返回结构化结果。"""

from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.capabilities.spec import ToolContext, ToolSpec
from app.core.config import Settings
from app.core.errors import ApplicationError

WEB_SEARCH_TOOL = "web_search"
TAVILY_ENDPOINT = "https://api.tavily.com/search"
_MAX_AUDIT_SOURCES = 5
_URL_CREDENTIAL_PARAMETERS = {
    "access_token", "api_key", "apikey", "auth", "authorization", "key", "password", "session",
    "sessionid", "sig", "signature", "token", "x-amz-credential", "x-amz-signature", "x-amz-security-token",
}


class WebSearchArgs(BaseModel):
    """联网搜索参数；只读查询，无副作用。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    query: str = Field(min_length=1, max_length=500)
    max_results: int = Field(default=5, ge=1, le=10)


def _audit_source_url(value: object) -> str | None:
    """从外部响应中选择有界的普通网页地址，排除带授权信息的地址。"""
    if not isinstance(value, str) or len(value) > 500 or any(char.isspace() for char in value):
        return None
    try:
        url = urlsplit(value)
        if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None:
            return None
        if any(key.casefold() in _URL_CREDENTIAL_PARAMETERS for key, _ in parse_qsl(url.query)):
            return None
    except ValueError:
        return None
    return value


def web_search_audit(query: str, result: object) -> dict[str, object]:
    """为两种联网搜索入口生成相同的有界时间线摘要。

    Args:
        query: 实际提交的搜索词。
        result: 搜索结果列表所在的工具响应。

    Returns:
        检索词、真实结果数量与少量标题和链接，适用于问答历史。
    """
    audit: dict[str, object] = {"query": " ".join(query.split())[:200]}
    results = result.get("results") if isinstance(result, dict) else None
    if not isinstance(results, list):
        return audit
    titles: dict[str, str] = {}
    for row in results:
        if not isinstance(row, dict) or (url := _audit_source_url(row.get("url"))) is None or url in titles:
            continue
        title = row.get("title")
        titles[url] = " ".join(title.split())[:120] if isinstance(title, str) else ""
        if len(titles) >= _MAX_AUDIT_SOURCES:
            break
    return {
        **audit, "result_count": len(results), "urls": list(titles),
        "sources": [{"title": title, "url": url} for url, title in titles.items()],
    }


async def search_tavily(
    api_key: str, query: str, max_results: int, timeout_seconds: float, *, search_depth: str = "basic"
) -> list[dict[str, Any]]:
    """调用 Tavily 搜索 API。

    Args:
        api_key: Tavily API Key。
        query: 搜索问题。
        max_results: 返回条数。
        timeout_seconds: 超时秒数。

    Returns:
        搜索结果列表。

    Raises:
        ApplicationError: 搜索失败。
    """
    try:
        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            response = await client.post(
                TAVILY_ENDPOINT,
                json={
                    "api_key": api_key,
                    "query": query,
                    "max_results": max_results,
                    "search_depth": search_depth,
                },
            )
            response.raise_for_status()
            data = response.json()
            results = data.get("results") if isinstance(data, dict) else None
            if not isinstance(results, list):
                raise ValueError("搜索响应缺少结果列表")
            return [r for r in results if isinstance(r, dict)]
    except httpx.TimeoutException:
        raise ApplicationError("WEB_SEARCH_TIMEOUT", "联网搜索超时", 504) from None
    except httpx.HTTPStatusError as exc:
        raise ApplicationError("WEB_SEARCH_FAILED", f"搜索服务返回错误 {exc.response.status_code}", 502) from exc
    except Exception as exc:
        raise ApplicationError("WEB_SEARCH_FAILED", "联网搜索失败", 502) from exc


def web_search_spec(settings: Settings) -> ToolSpec:
    """构造联网搜索工具声明。

    Args:
        settings: 超时与返回条数配置。

    Returns:
        只读搜索工具。
    """

    async def handler(context: ToolContext, arguments: BaseModel) -> object:
        """搜索网页并返回结构化结果。

        Args:
            context: 可信运行上下文。
            arguments: 搜索参数。

        Returns:
            搜索结果列表。
        """
        if not isinstance(arguments, WebSearchArgs):
            raise TypeError("搜索参数类型不正确")
        from app.services.personal_credentials import read_credentials

        async with context.factory() as session:
            credentials = await read_credentials(session, context.settings, context.scope, "tavily_search")
        api_key = credentials["api_key"]
        results = await search_tavily(
            api_key, arguments.query, min(arguments.max_results, settings.web_search_max_results),
            settings.web_search_timeout_seconds,
        )
        # 清洗结果，只保留安全字段。
        clean = []
        for item in results:
            clean.append(
                {
                    "title": str(item.get("title", ""))[:200],
                    "url": str(item.get("url", ""))[:500],
                    "content": str(item.get("content", ""))[:500],
                    "score": item.get("score"),
                }
            )
        return {"query": arguments.query, "results": clean}

    def audit(arguments: BaseModel, result: object) -> dict[str, object]:
        """审计只保存查询和结果摘要，不保存完整网页内容。

        Args:
            arguments: 搜索参数。
            result: 搜索结果。

        Returns:
            脱敏审计摘要。
        """
        assert isinstance(arguments, WebSearchArgs)
        return web_search_audit(arguments.query, result)

    return ToolSpec(
        key=WEB_SEARCH_TOOL,
        version=1,
        display_name="联网搜索",
        description="搜索互联网获取最新信息。适合需要实时数据、新闻、技术文档或公开资料的问题。",
        args_model=WebSearchArgs,
        risk="read",
        approval="never",
        timeout_seconds=settings.web_search_timeout_seconds,
        quota_per_run=settings.tool_search_max_calls_per_run,
        budget_kind="search",
        handler=handler,
        audit=audit,
        connector_key="tavily_search",
    )
