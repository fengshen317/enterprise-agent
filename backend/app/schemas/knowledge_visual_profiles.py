"""知识库视觉版面服务配置契约。"""

from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator


class VisualProfileDraft(BaseModel):
    """管理员配置的内部视觉解析服务档案。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    url: str = Field(min_length=1, max_length=500)
    model: str = Field(min_length=1, max_length=100)
    revision: str = Field(min_length=1, max_length=100)
    enabled: bool = True

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        """不允许凭据、查询参数或片段混入服务地址和日志。"""
        url = value.rstrip("/")
        parsed = urlsplit(url)
        _ = parsed.port
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("请填写有效的 HTTP(S) 视觉服务地址")
        if parsed.query or parsed.fragment or any(ord(char) < 32 for char in url):
            raise ValueError("视觉服务地址不能包含查询参数、片段或控制字符")
        return url

    @field_validator("model", "revision")
    @classmethod
    def validate_identity(cls, value: str) -> str:
        """限制模型标识，避免空白或控制字符进入任务快照。"""
        if not value or any(ord(char) < 32 for char in value):
            raise ValueError("模型名称或修订号无效")
        return value


class VisualProfilesView(BaseModel):
    """系统视觉解析档案池、默认档案与部署兼容状态。"""

    profile: VisualProfileDraft | None
    source: Literal["deployment", "saved", "unset"]
    active_profile_id: str | None = None
    profiles: list["VisualProfileOption"] = Field(default_factory=list)


class VisualProfileOption(BaseModel):
    """一个可用于后续解析任务的视觉档案。"""

    id: str
    profile: VisualProfileDraft
    source: Literal["deployment", "saved"]
    reference_count: int = 0


VisualProfilesView.model_rebuild()


class VisualProfileTest(BaseModel):
    """视觉服务连接探测结果。"""

    ok: bool
    latency_ms: int
    message: str
