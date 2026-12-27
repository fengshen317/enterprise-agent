"""仅接收本人明确保存的短文本。"""

import re
from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

MAX_CONTENT = 300
MAX_PER_SCOPE = 20
MAX_ACTIVE = 4
SECRET = re.compile(
    r"(?i)(?:密码|口令|验证码|密钥|访问令牌|password|passwd|api[-_ ]?key|access[-_ ]?token|secret|authorization)"
    r"\s*(?:是|为|[:：=])\s*\S|(?:\bBearer\s+|\bsk-)[a-z0-9._\-]{8,}|-----BEGIN [\w ]*PRIVATE KEY-----"
)


class MemoryText(BaseModel):
    """只接受偏好或本人提供的背景，不开放用户、空间等可伪造的字段。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    content: str = Field(min_length=1, max_length=MAX_CONTENT)

    @field_validator("content")
    @classmethod
    def check_sensitive(cls, value: str) -> str:
        """常见密钥误粘时拒绝写入，不在错误消息中回显原文。"""
        if SECRET.search(value) or "\x00" in value:
            raise ValueError("请移除口令、密钥或验证码")
        return value


class MemoryCreate(MemoryText):
    """空项目代表当前工作空间的个人记忆。"""

    project_id: UUID | None = None


class MemoryUpdate(BaseModel):
    """带版本修改，避免多个标签页用旧内容覆盖新偏好。"""

    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    content: str | None = None
    enabled: StrictBool | None = None

    @model_validator(mode="after")
    def check_patch(self) -> Self:
        """编辑和单条开关使用同一个冲突检测。"""
        if self.content is None and self.enabled is None:
            raise ValueError("缺少修改内容")
        if self.content is not None:
            self.content = MemoryText(content=self.content).content
        return self


class MemorySettings(BaseModel):
    """关闭后不再注入，原记忆仍可查看或删除。"""

    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class MemoryView(BaseModel):
    """个人管理页中的一条完整记忆。"""

    model_config = ConfigDict(from_attributes=True)
    id: UUID
    project_id: UUID | None
    content: str
    enabled: bool
    version: int
    updated_at: datetime


class MemoryLibrary(MemorySettings):
    """按当前对话或新对话所在项目过滤后的可管理条目。"""

    project_id: UUID | None
    project_name: str | None
    items: list[MemoryView]
    max_active: int = MAX_ACTIVE
    max_per_scope: int = MAX_PER_SCOPE
    max_content: int = MAX_CONTENT


class MemoryChoice(BaseModel):
    """本轮只能减少可用记忆，不能指定他人的记忆或切换项目。"""

    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool = True
    excluded_ids: list[UUID] = Field(default_factory=list, max_length=2 * MAX_PER_SCOPE)

    @field_validator("excluded_ids")
    @classmethod
    def normalize(cls, values: list[UUID]) -> list[UUID]:
        """相同集合使用一致的幂等参数。"""
        return sorted(set(values))


class MemoryReference(BaseModel):
    """运行仅记录身份和版本，不复制正文。"""

    id: UUID
    scope: Literal["personal", "project"]
    version: int
