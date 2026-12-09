"""知识库嵌入连接的管理接口字段。"""

from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator


class EmbeddingProfileView(BaseModel):
    """展示连接标识及凭据状态。"""

    id: str
    url: str
    model: str
    revision: str
    dimensions: int
    has_key: bool
    source: Literal["deployment", "saved"]
    available_to_members: bool = False
    reference_count: int = 0


class EmbeddingProfileAvailability(BaseModel):
    """系统管理员控制新知识库是否可以绑定该向量档案。"""

    model_config = ConfigDict(extra="forbid")
    available_to_members: bool


class EmbeddingProfilesView(BaseModel):
    """同时返回当前默认和可选择的历史档案。"""

    active: EmbeddingProfileView
    profiles: list[EmbeddingProfileView]


class EmbeddingProfileFields(BaseModel):
    """OpenAI 兼容嵌入连接的非敏感字段。"""

    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1, max_length=500)
    model: str = Field(min_length=1, max_length=200)
    revision: str = Field(min_length=1, max_length=100)
    dimensions: int = Field(strict=True, ge=1, le=65536)
    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        """限制为不携带凭据的 API Base URL，以免密钥进入地址和日志。"""
        url = value.strip().rstrip("/")
        if any(ch.isspace() or ord(ch) < 32 or ch in "\\\x7f?#" for ch in url):
            raise ValueError("嵌入服务地址无效")
        parsed = urlsplit(url)
        _ = parsed.port
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path.endswith("/embeddings")
        ):
            raise ValueError("请填写 HTTP(S) 嵌入服务 API Base URL")
        return url

    @field_validator("model", "revision")
    @classmethod
    def validate_identity(cls, value: str) -> str:
        """兼容原向量集合的标识计算，避免模型与修订边界歧义。"""
        if not value.strip() or any(ord(ch) < 32 or ch in "|\x7f" for ch in value):
            raise ValueError("模型或修订号格式无效")
        return value.strip()


class EmbeddingProfileDraft(EmbeddingProfileFields):
    """要测试或保存的嵌入连接及凭据操作。"""

    api_key: SecretStr | None = Field(default=None, max_length=10000)
    clear_key: bool = Field(default=False, strict=True)

    @field_validator("api_key")
    @classmethod
    def validate_key(cls, value: SecretStr | None) -> SecretStr | None:
        """将表单留空视为沿用已保存凭据，并校验 HTTP 请求头字符。"""
        if value is None:
            return None
        raw = value.get_secret_value()
        if not raw.isascii() or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
            raise ValueError("API Key 格式无效")
        return SecretStr(raw.strip()) if raw.strip() else None

    @model_validator(mode="after")
    def validate_key_action(self) -> Self:
        """避免一次提交同时替换和清除凭据。"""
        if self.clear_key and self.api_key is not None:
            raise ValueError("请仅选择更新或清除 API Key")
        return self


class EmbeddingConnectionTest(BaseModel):
    """返回固定诊断、实际维度和耗时，省略上游原文。"""

    ok: bool
    actual_dimensions: int | None
    latency_ms: int
    message: str
