"""连接器服务：配置 CRUD、密钥管理与热更新触发。"""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.connectors.base import ConnectorError
from app.connectors.catalog import BUILTIN_CONNECTORS, IMA, PERSONAL_CONNECTORS, QQ_MAIL, TMEET, YANGJIBAO, get_builtin
from app.connectors.personal_cli import PersonalCliConnector, personal_holdings
from app.connectors.registry import ConnectorRegistry
from app.connectors.rss import RssConnector
from app.core.errors import ApplicationError
from app.models.config import IntegrationConfig
from app.models.connector import Connector as ConnectorRow
from app.schemas.auth import ResourceScope
from app.schemas.connectors import (
    ConnectorDetail,
    ConnectorHealthView,
    ConnectorTestResult,
    ConnectorToolView,
    ConnectorView,
    YangJiBaoPortfolioView,
)
from app.services.personal_credentials import read_credentials

logger = logging.getLogger(__name__)
_CURRENT_DESCRIPTIONS = {item.key: item.description for item in (IMA, QQ_MAIL, TMEET, YANGJIBAO)}


class ConnectorService:
    """连接器配置管理；密钥存 integration_configs，非密钥存 connectors.config。"""

    def __init__(
        self,
        factory: async_sessionmaker[AsyncSession],
        registry: ConnectorRegistry,
    ) -> None:
        """保存依赖。

        Args:
            factory: 数据库会话工厂。
            registry: 连接器注册表（热更新触发点）。
        """
        self._factory = factory
        self._registry = registry

    async def list_connectors(self) -> list[ConnectorView]:
        """列出全部连接器。

        Returns:
            连接器列表视图。
        """
        descriptors = self._registry.catalog()
        return [
            ConnectorView(
                key=d.key,
                kind=d.kind,
                name=d.name,
                description=_CURRENT_DESCRIPTIONS.get(d.key, d.description),
                icon=d.icon,
                enabled=d.enabled,
                status=d.status,
                tool_count=d.tool_count,
                last_error=d.last_error,
                **ConnectorHealthView.model_validate(d, from_attributes=True).model_dump(),
            )
            for d in descriptors
        ]

    async def get_detail(self, key: str, *, user_id: UUID | None = None) -> ConnectorDetail:
        """获取连接器详情（含工具和配置值）。

        Args:
            key: 连接器标识。
            user_id: 登录账号，用于提供个人持仓入口。

        Returns:
            连接器详情。

        Raises:
            ApplicationError: 连接器不存在。
        """
        desc = self._registry.descriptor(key)
        if desc is None:
            raise ApplicationError("CONNECTOR_NOT_FOUND", "连接器不存在", 404)

        connector = self._registry.resolve(key)
        config_fields: list[dict[str, Any]] = []
        tools: list[ConnectorToolView] = []
        config_values: dict[str, str] = {}

        if connector is not None:
            config_fields = [
                {
                    "key": f.key,
                    "label": f.label,
                    "field_type": f.field_type,
                    "required": f.required,
                    "default": f.default,
                    "placeholder": f.placeholder,
                    "is_secret": f.is_secret,
                }
                for f in connector.config_fields()
            ]
            try:
                defs = await connector.list_tools()
                tools = [
                    ConnectorToolView(
                        name=d.name,
                        description=d.description,
                        input_schema=d.input_schema,
                        risk=d.risk,
                        approval=d.approval,
                    )
                    for d in defs
                ]
            except Exception:
                pass

        # connector 不可用（如 disabled）时从内置目录获取配置字段和工具
        if not config_fields and key not in PERSONAL_CONNECTORS:
            builtin = get_builtin(key)
            if builtin is not None:
                config_fields = [dict(f) for f in builtin.config_fields]

        # 读取配置值（密钥掩码）
        async with self._factory() as session:
            row = (await session.execute(select(ConnectorRow).where(ConnectorRow.key == key))).scalar_one_or_none()
            if row is not None:
                raw_config = row.config if isinstance(row.config, dict) else {}
                for field in config_fields:
                    if field["is_secret"]:
                        # 从 integration_configs 读取密钥并掩码
                        secret_key = f"connector.{key}.{field['key']}"
                        secret = await session.get(IntegrationConfig, secret_key)
                        if secret is not None:
                            config_values[field["key"]] = _mask(secret.value)
                    else:
                        config_values[field["key"]] = str(raw_config.get(field["key"], field["default"]))

        return ConnectorDetail(
            key=desc.key,
            kind=desc.kind,
            name=desc.name,
            description=_CURRENT_DESCRIPTIONS.get(desc.key, desc.description),
            icon=desc.icon,
            enabled=desc.enabled,
            status=desc.status,
            last_error=desc.last_error,
            **ConnectorHealthView.model_validate(desc, from_attributes=True).model_dump(),
            config_fields=config_fields,
            config_values=config_values,
            tools=tools,
        )

    async def get_yangjibao_holdings(self, scope: ResourceScope) -> YangJiBaoPortfolioView:
        """同步当前绑定账号的私有持仓，保留安全的失败提示。"""
        connector = self._registry.resolve(YANGJIBAO.key)
        if not isinstance(connector, PersonalCliConnector):
            raise ApplicationError("CONNECTOR_NOT_FOUND", "养基宝持仓连接器未启用", 404)
        async with self._factory() as session:
            credentials = await read_credentials(session, self._registry._settings, scope, YANGJIBAO.key)
        try:
            async with personal_holdings(self._registry._settings, scope, credentials) as personal:
                return await personal.read_portfolio(scope.user_id)
        except ConnectorError as exc:
            status = {"not_logged_in": 409, "not_configured": 409, "timeout": 504}.get(exc.code, 502)
            raise ApplicationError("YANGJIBAO_HOLDINGS_UNAVAILABLE", exc.message, status) from exc

    async def update_config(self, key: str, config: dict[str, Any], secrets: dict[str, str]) -> ConnectorDetail:
        """更新连接器配置（非密钥 + 密钥），并触发热更新。

        Args:
            key: 连接器标识。
            config: 非密钥配置。
            secrets: 密钥字段（写入 integration_configs）。

        Returns:
            更新后的连接器详情。

        Raises:
            ApplicationError: 连接器不存在。
        """
        desc = self._registry.descriptor(key)
        if desc is None:
            raise ApplicationError("CONNECTOR_NOT_FOUND", "连接器不存在", 404)

        if key in PERSONAL_CONNECTORS:
            raise ApplicationError("PERSONAL_ACCOUNT_REQUIRED", "请在个人账号绑定区保存凭证", 409)
        if key == "rss" and "feeds" in config:
            from app.connectors.rss import configured_feeds

            try:
                # 在落库前校验，错误输入不会替换现有的可用订阅。
                urls = configured_feeds(config)
            except ConnectorError as exc:
                raise ApplicationError("CONNECTOR_INVALID_CONFIG", exc.message, 422) from exc
            # API 也接受数组，统一保存为表单能直接编辑的 JSON 字符串。
            config = {**config, "feeds": json.dumps(urls, ensure_ascii=False)}

        async with self._factory.begin() as session:
            row = (await session.execute(select(ConnectorRow).where(ConnectorRow.key == key))).scalar_one_or_none()
            if row is None:
                raise ApplicationError("CONNECTOR_NOT_FOUND", "连接器不存在", 404)

            # 合并非密钥配置
            merged = dict(row.config) if isinstance(row.config, dict) else {}
            merged.update(config)
            row.config = merged

            # 写入密钥到 integration_configs
            for field_name, value in secrets.items():
                if not value:
                    continue
                secret_key = f"connector.{key}.{field_name}"
                existing = await session.get(IntegrationConfig, secret_key)
                if existing is None:
                    session.add(IntegrationConfig(key=secret_key, value=value))
                else:
                    existing.value = value

        # 热更新连接器
        await self._registry.refresh(key)
        return await self.get_detail(key)

    async def set_enabled(self, key: str, enabled: bool) -> ConnectorDetail:
        """启停连接器。

        Args:
            key: 连接器标识。
            enabled: 是否启用。

        Returns:
            更新后的连接器详情。
        """
        async with self._factory.begin() as session:
            row = (await session.execute(select(ConnectorRow).where(ConnectorRow.key == key))).scalar_one_or_none()
            if row is None:
                raise ApplicationError("CONNECTOR_NOT_FOUND", "连接器不存在", 404)
            row.enabled = enabled
            row.status = "disabled" if not enabled else "connected"

        await self._registry.refresh(key)
        return await self.get_detail(key)

    async def test_connection(self, key: str) -> ConnectorTestResult:
        """测试连接并重新发现工具。

        Args:
            key: 连接器标识。

        Returns:
            测试结果。
        """
        await self._registry.check_health(key)
        desc = self._registry.descriptor(key)
        if desc is None:
            raise ApplicationError("CONNECTOR_NOT_FOUND", "连接器不存在", 404)
        success = "工具已加载，个人凭证将在实际调用时验证" if key in PERSONAL_CONNECTORS else "连接正常"
        message = desc.last_error or (success if desc.status == "connected" else "连接失败")
        connector = self._registry.resolve(key) if key == "rss" else None
        if isinstance(connector, RssConnector):
            dns = await connector.preset_dns_summary()
            if dns:
                message = f"{message.rstrip('。')}。{dns}"
        return ConnectorTestResult(
            status=desc.status,
            message=message,
            tool_count=desc.tool_count,
            **ConnectorHealthView.model_validate(desc, from_attributes=True).model_dump(),
        )

    async def authenticate(self, key: str, scope: ResourceScope, *, poll: bool = False) -> dict[str, object]:
        """用当前管理员的可信身份发起或继续连接器授权。

        Args:
            key: 连接器标识。
            scope: 当前工作台用户及空间。
            poll: 是否查询养基宝扫码进度并提交已确认的绑定。

        Returns:
            已过滤的扫码或授权进度。

        Raises:
            ApplicationError: 连接器不存在或不支持认证。
        """
        if self._registry.descriptor(key) is None:
            raise ApplicationError("CONNECTOR_NOT_FOUND", "连接器不存在", 404)
        try:
            return await self._registry.personal_auth.authorize(key, scope, poll=poll)
        except ConnectorError as exc:
            raise ApplicationError("CONNECTOR_AUTH_UNAVAILABLE", exc.message, 409) from exc

    async def list_builtins(self) -> list[dict[str, Any]]:
        """列出内置连接器模板（含已安装状态）。

        Returns:
            内置模板列表，每个含 key/kind/name/description/icon/installed/config_fields。
        """
        installed_keys: set[str] = set()
        async with self._factory() as session:
            rows = (await session.execute(select(ConnectorRow.key))).scalars().all()
            installed_keys = set(rows)

        result: list[dict[str, Any]] = []
        for item in BUILTIN_CONNECTORS:
            result.append(
                {
                    "key": item.key,
                    "kind": item.kind,
                    "name": item.name,
                    "description": item.description,
                    "icon": item.icon,
                    "installed": item.key in installed_keys,
                    "config_fields": [dict(f) for f in item.config_fields],
                }
            )
        return result

    async def install_builtin(self, key: str) -> ConnectorDetail:
        """从内置模板安装连接器。

        Args:
            key: 内置连接器标识。

        Returns:
            安装后的连接器详情。

        Raises:
            ApplicationError: 模板不存在或已安装。
        """
        builtin = get_builtin(key)
        if builtin is None:
            raise ApplicationError("CONNECTOR_NOT_FOUND", "内置连接器不存在", 404)

        async with self._factory.begin() as session:
            existing = (await session.execute(select(ConnectorRow).where(ConnectorRow.key == key))).scalar_one_or_none()
            if existing is not None:
                raise ApplicationError("CONNECTOR_ALREADY_INSTALLED", "连接器已安装", 409)
            row = ConnectorRow(
                key=builtin.key,
                kind=builtin.kind,
                name=builtin.name,
                description=builtin.description,
                icon=builtin.icon,
                enabled=False,
                config=dict(builtin.default_config),
                status="disabled",
            )
            session.add(row)

        await self._registry.refresh(key)
        return await self.get_detail(key)


def _mask(value: str) -> str:
    """密钥掩码：保留前 3 后 3。

    Args:
        value: 原始密钥。

    Returns:
        掩码后的字符串。
    """
    if len(value) <= 6:
        return "***"
    return value[:3] + "***" + value[-3:]
