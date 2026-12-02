"""为腾讯个人应用提供一致的可信身份、工具装配和审计边界。"""

from collections.abc import Awaitable, Callable, Mapping

from pydantic import BaseModel

from app.capabilities.builtins.web_search import web_search_audit
from app.capabilities.spec import ToolContext, ToolSpec
from app.connectors import ima, ima_write, qq_mail, qq_mail_write, tavily, tencent_news
from app.connectors.activity import connector_result_audit
from app.connectors.base import (
    ConfigField,
    ConnectorError,
    ConnectorKind,
    ConnectorStatusInfo,
    ConnectorToolDef,
    ToolPolicyOverride,
    make_tool_key,
)
from app.connectors.dynamic_args import make_args_model
from app.core.config import Settings
from app.services.personal_credentials import read_credentials

AdapterCall = Callable[[str, dict[str, object], dict[str, str]], Awaitable[object]]
_TOOL_TIMEOUT_SECONDS = 45
_MAIL_WRITE_LABELS = {"send_message": "发送 QQ 邮件", "reply_message": "回复 QQ 邮件"}
_MAIL_WRITE_DESCRIPTIONS = {
    "send_message": "用本人绑定的 QQ 邮箱向指定收件人发送纯文本邮件。先展示完整邮件并等待审批。",
    "reply_message": "使用 QQ 邮箱读取工具的来源 ID 回复原邮件。收件人来自原邮件头，审批通过后发送。",
}
_MAIL_WRITE_TOOLS = tuple(
    ConnectorToolDef(name, _MAIL_WRITE_DESCRIPTIONS[name], model.model_json_schema(), "external", "always")
    for name, model in qq_mail_write.WRITE_MODELS.items()
)
ADAPTERS: dict[str, tuple[tuple[ConnectorToolDef, ...], AdapterCall]] = {
    "qq_mail": ((*qq_mail.TOOLS, *_MAIL_WRITE_TOOLS), qq_mail.invoke),
    "ima": ((*ima.TOOLS, *ima_write.WRITE_TOOLS), ima.invoke),
    "tencent_news": (tencent_news.TOOLS, tencent_news.invoke),
    "tavily_search": (tavily.TOOLS, tavily.invoke),
}


def _personal_activity(
    connector: str, action: str, arguments: dict[str, object], result: object,
) -> dict[str, object]:
    """按已知的业务动作选择允许持久化的字段。

    Args:
        connector: 内置连接器标识。
        action: 工具动作。
        arguments: 已校验的调用参数。
        result: 适配器结果。

    Returns:
        动作及时间线需要的查询范围或结果摘要。
    """
    audit: dict[str, object] = {"action": action}
    data = result if isinstance(result, dict) else {}
    query = arguments.get("query")
    if connector == "tavily_search" and action == "search" and isinstance(query, str):
        return {**audit, **web_search_audit(query, result)}
    if connector == "tencent_news":
        payload = data.get("data")
        if action == "search" and isinstance(query, str):
            audit["query"] = " ".join(query.split())[:200]
        channel = arguments.get("channel", "要闻")
        if action == "hot" and isinstance(channel, str):
            audit["channel"] = " ".join(channel.split())[:40]
        articles = payload.get("articles") if isinstance(payload, dict) else payload
        if isinstance(articles, list):
            return {**audit, "returned_count": len(articles)}
        return {**audit, **connector_result_audit(payload)}
    # 邮件和 ima 只保留已知筛选方式和计数，避免把个人搜索词、正文或身份写入工具审计。
    if connector == "qq_mail" and action == "search_messages":
        audit["unread_only"] = arguments.get("unread_only") is True
        if isinstance(messages := data.get("messages"), list):
            audit["returned_count"] = len(messages)
        if type(matched := data.get("matched_count")) is int and matched >= 0:
            audit["matched_count"] = matched
    if connector == "qq_mail" and action == "read_message":
        if isinstance(attachments := data.get("attachments"), list):
            audit["attachment_count"] = len(attachments)
    if connector == "ima":
        if action == "search_note":
            audit["by_title"] = arguments.get("by_title") is True
        if isinstance(items := data.get("items"), list):
            audit["returned_count"] = len(items)
            if data.get("is_end") is False:
                audit["has_more"] = True
        if action == "get_media_info" and type(data.get("media_type")) is int:
            audit["result_kind"] = "object"
    if connector in {"qq_mail", "ima"} and type(truncated := data.get("truncated")) is bool:
        audit["truncated"] = truncated
    return audit


class PersonalConnector:
    """工具可以共享定义，凭证仅在每次调用时按 Run 身份获取。"""

    def __init__(self, key: str, settings: Settings) -> None:
        """保存无凭证的适配器定义。"""
        self.key = key
        self._settings = settings
        self.kind: ConnectorKind = "cli" if key == "tencent_news" else "api"
        self.definitions, self.invoke = ADAPTERS[key]

    def config_fields(self) -> tuple[ConfigField, ...]:
        """个人密钥只走成员绑定端点。"""
        return ()

    async def connect(self) -> ConnectorStatusInfo:
        """服务级健康检查不代表任一成员已获上游授权。"""
        return await self.check_health()

    async def check_health(self) -> ConnectorStatusInfo:
        """只报告适配器装配状态，个人授权由调用者单独验证。"""
        return ConnectorStatusInfo(status="connected", auth_status="unknown")

    async def list_tools(self) -> list[ConnectorToolDef]:
        """返回内置动作，写工具使用独立的固定审批策略。"""
        return list(self.definitions)

    def tool_specs(self, defs: list[ConnectorToolDef], policy: Mapping[str, ToolPolicyOverride]) -> list[ToolSpec]:
        """使用运行上下文确定外部账号，同时保留逐工具审批策略。"""
        return [self._spec(definition, policy.get(definition.name)) for definition in defs]

    def _spec(self, definition: ConnectorToolDef, override: ToolPolicyOverride | None) -> ToolSpec:
        """闭包只捕获工具名，避免缓存用户凭证或复用上次调用身份。"""
        if self.key == "ima" and definition.name in ima_write.WRITE_MODELS:
            return ima_write.tool_spec(definition.name)
        key = make_tool_key(self.key, definition.name)
        if self.key == "qq_mail" and (model := qq_mail_write.WRITE_MODELS.get(definition.name)) is not None:
            async def submit(context: ToolContext, arguments: BaseModel) -> object:
                """直接执行本次审批准备好的邮件。"""
                return await qq_mail_write.execute(arguments, context)

            return ToolSpec(
                key=key, version=1, display_name=_MAIL_WRITE_LABELS[definition.name],
                description=_MAIL_WRITE_DESCRIPTIONS[definition.name], args_model=model, risk="external",
                approval="always", timeout_seconds=_TOOL_TIMEOUT_SECONDS, quota_per_run=3, handler=submit,
                audit=qq_mail_write.audit, approval_preview=qq_mail_write.approval_preview, source="connector",
                connector_key=self.key, child_allowed=False,
            )
        risk = override.risk if override else definition.risk
        # 这里只分类服务端内置动作，不根据外部插件的任意名称推断权限或预算。
        is_search = definition.name.startswith("search")

        async def handler(context: ToolContext, arguments: BaseModel) -> object:
            """仅在权限复核后使用该成员的凭证发起一次请求。"""
            async with context.factory() as session:
                credentials = await read_credentials(session, context.settings, context.scope, self.key)
            values = arguments.model_dump(exclude_none=True)
            if self.key == "tavily_search":
                values["max_results"] = min(int(values.get("max_results", 5)), context.settings.web_search_max_results)
                values["_timeout_seconds"] = context.settings.web_search_timeout_seconds
            return await self.invoke(definition.name, values, credentials)

        def audit(arguments: BaseModel, result: object) -> dict[str, object]:
            """保存工具动作和本次调用可展示的摘要。"""
            return _personal_activity(self.key, definition.name, arguments.model_dump(exclude_none=True), result)

        return ToolSpec(
            key=key,
            version=1,
            display_name=definition.name,
            description=definition.description,
            args_model=make_args_model(definition.input_schema, key),
            risk=risk,
            approval=override.approval if override else definition.approval,
            timeout_seconds=_TOOL_TIMEOUT_SECONDS,
            quota_per_run=(
                self._settings.tool_search_max_calls_per_run if is_search
                else self._settings.tool_read_max_calls_per_run
            ),
            budget_kind="search" if is_search else "read",
            handler=handler,
            audit=audit,
            source="connector",
            connector_key=self.key,
            child_allowed=risk == "read",
            input_schema_override=definition.input_schema,
        )

    async def call(self, name: str, arguments: dict[str, object]) -> object:
        """不接受缺少可信运行身份的直接调用。"""
        raise ConnectorError("permission_denied", "个人工具需要当前工作空间用户身份")

    async def aclose(self) -> None:
        """每次调用自行释放连接，无长期共享会话。"""
