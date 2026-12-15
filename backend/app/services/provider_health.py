"""服务商目录检测，不发起计费推理，不保存密钥或模型列表。"""

import asyncio
import hashlib
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import httpx
from pydantic import BaseModel, SecretStr

from app.core.errors import ApplicationError
from app.services.model_catalog import read_catalog

if TYPE_CHECKING:
    from app.services.config_service import ConfigService
    from app.services.embedding_profiles import EmbeddingProfiles

_INTERVAL = 24 * 3600
_REFRESH = 5 * 60
_POLL = 15 * 60
_PREFLIGHT_TIMEOUT = 4
logger = logging.getLogger(__name__)


def _quota_exhausted(response: "httpx.Response") -> bool:
    """只读取有限的服务商错误标识，避免把上游原文写入解析记录。"""
    import json

    body = bytearray()
    try:
        for part in response.iter_bytes():
            if len(body) + len(part) > 8192:
                return False
            body.extend(part)
        data = json.loads(body)
    except (ValueError, httpx.HTTPError, httpx.StreamError, RecursionError):
        return False
    error = data.get("error", data) if isinstance(data, dict) else None
    return isinstance(error, dict) and any(
        str(error.get(field, "")).lower() in {"insufficient_quota", "insufficient_balance", "quota_exceeded"}
        for field in ("code", "type")
    )


def model_failure(exc: Exception) -> ApplicationError:
    """模型端的认证失败不得作为应用登录过期返回给浏览器。"""
    if isinstance(exc, httpx.TimeoutException):
        return ApplicationError("MODEL_TIMEOUT", "模型请求超时，请检查网络或稍后重试", 504)
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status == 401:
            return ApplicationError("MODEL_AUTH_DENIED", "模型认证失败（401），请管理员核对服务地址和 API Key", 422)
        if status == 402 or (status in {403, 429} and _quota_exhausted(exc.response)):
            return ApplicationError("MODEL_QUOTA_EXHAUSTED", f"模型余额或额度不足（{status}），请检查账户和配额", 422)
        if status == 403:
            return ApplicationError("MODEL_FORBIDDEN", "模型访问被拒绝（403），请检查模型权限和区域限制", 422)
        if status == 429:
            return ApplicationError("MODEL_RATE_LIMITED", "模型服务限流（429），请检查频率和额度", 503)
        if status >= 500:
            return ApplicationError("MODEL_SERVER_ERROR", f"模型服务异常（{status}），请稍后重试", 502)
        return ApplicationError("MODEL_REQUEST_FAILED", f"模型请求被拒绝（{status}），请检查模型和接口", 422)
    return ApplicationError("MODEL_NETWORK_ERROR", "无法连接模型服务，请检查网络和服务地址", 502)


class Report(BaseModel):
    """仅返回安全的诊断结果。"""

    checked_at: datetime
    code: str
    message: str
    count: int = 0


class ProviderHealth:
    """按完整地址与当前凭据隔离结果，API 和解析进程分别维护短期缓存。"""

    def __init__(self) -> None:
        """同一服务的并发任务共用检测结果。"""
        self.reports: dict[str, Report] = {}
        self.sources: dict[str, str] = {}
        self.locks = [asyncio.Lock() for _ in range(32)]

    @staticmethod
    def fingerprint(url: str, key: SecretStr) -> str:
        """凭据摘要只用于进程内匹配，不写日志和响应。"""
        return hashlib.sha256((url.rstrip("/") + "\0" + key.get_secret_value()).encode()).hexdigest()

    def snapshot(self) -> dict[str, Report]:
        """按企业连接引用返回最近检测结果。"""
        return {source: self.reports[ref] for source, ref in self.sources.items() if ref in self.reports}

    def record(
        self, source: str, url: str, key: SecretStr, count: int, failure: ApplicationError | None = None,
    ) -> None:
        """复用管理员获取目录及轮换成功的证据，避免页面刷新后又显示旧故障。"""
        ref = self.fingerprint(url, key)
        self.sources[source] = ref
        self.reports[ref] = Report(
            checked_at=datetime.now(UTC), count=count,
            code=failure.code if failure else ("OK" if count else "EMPTY"),
            message=str(failure) if failure else ("目录可读" if count else "目录为空，请检查模型授权或服务地址"),
        )

    async def check(self, url: str, key: SecretStr, *, source: str = "", age: int = _REFRESH) -> Report:
        """同址更换密钥后不复用旧结果，手动检测可指定零缓存。"""
        ref = self.fingerprint(url, key)
        if source:
            self.sources[source] = ref
        async with self.locks[int(ref[:4], 16) % len(self.locks)]:
            now = datetime.now(UTC)
            cached = self.reports.get(ref)
            if cached and (now - cached.checked_at).total_seconds() < age:
                return cached
            try:
                async with asyncio.timeout(_PREFLIGHT_TIMEOUT):
                    items = await read_catalog(url.rstrip("/") + "/models", key.get_secret_value())
                report = Report(checked_at=now, code="OK" if items else "EMPTY", count=len(items),
                                message="目录可读" if items else "目录为空，请检查模型授权或服务地址")
            except TimeoutError:
                report = Report(checked_at=now, code="MODEL_CATALOG_TIMEOUT", message="目录检测超时，请检查网络")
            except ApplicationError as exc:
                report = Report(checked_at=now, code=exc.code, message=str(exc))
            latest = self.reports.get(ref)
            if latest and latest.checked_at > now:
                return latest
            self.reports[ref] = report
            return report

    async def preflight(self, url: str, key: SecretStr, purpose: str = "模型") -> None:
        """只有目录明确返回 401 才阻断依赖此密钥的任务，目录不兼容不阻止正常推理。"""
        if key.get_secret_value():
            report = await self.check(url, key)
            if report.code == "MODEL_CATALOG_AUTH_DENIED":
                raise ApplicationError("MODEL_AUTH_DENIED", purpose + report.message, 422)

    async def monitor(self, config: "ConfigService", embeddings: "EmbeddingProfiles") -> None:
        """启动后巡检已有企业连接，新连接在后续扫描中纳入。"""
        while True:
            try:
                options = await config.capabilities(admin=True)
                refs = {ref: url for url, ref in options.providers.items()}
                for option in options.options:
                    if option.credential_ref and option.address:
                        refs[option.credential_ref] = option.address
                for model in await config.list_model_profiles():
                    if model.provider == "openai_compatible" and model.has_api_key and model.base_url:
                        refs["enterprise:" + str(model.id)] = model.base_url.rstrip("/")
                try:
                    for profile in (await embeddings.view()).profiles:
                        if profile.has_key and profile.source != "deployment":
                            refs["embedding:" + profile.id] = profile.url
                except ApplicationError:
                    logger.warning("embedding_profiles_unavailable")
                for source in self.sources.keys() - refs.keys():
                    self.sources.pop(source)
                for source, url in refs.items():
                    try:
                        key = (await embeddings.provider_key(source.split(":")[1], url)
                               if source.startswith("embedding:") else await config.provider_key(source, url))
                        if key.get_secret_value():
                            await self.check(url, key, source=source, age=_INTERVAL)
                    except ApplicationError:
                        self.sources.pop(source, None)
                current = set(self.sources.values())
                self.reports = {k: v for k, v in self.reports.items() if k in current}
            except Exception:
                logger.warning("provider_health_scan_failed")
            await asyncio.sleep(_POLL)
