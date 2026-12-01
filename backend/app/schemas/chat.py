"""问答接口契约，禁止返回模型凭证与内部异常。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.approval import ApprovalView
from app.schemas.report import ReportRef

RunStatus = Literal["pending", "running", "completed", "failed", "cancelled"]
MAX_CHAT_ATTACHMENTS = 4


class ConversationCreate(BaseModel):
    """创建本地对话的输入。"""

    title: str = Field(default="新对话", min_length=1, max_length=200)
    agent_profile_id: UUID | None = None

    @field_validator("title")
    @classmethod
    def clean_title(cls, value: str) -> str:
        """拒绝只有空白的标题。

        Args:
            value: 原始标题。

        Returns:
            去除首尾空白的标题。
        """
        if not value.strip():
            raise ValueError("标题不能为空")
        return value.strip()


class ComposerSelection(BaseModel):
    """本次提交显式选择的模型与能力，省略时沿用账号和智能体默认配置。"""

    model_config = ConfigDict(extra="forbid")
    model: UUID | Literal["shared"] | None = None
    skills: list[UUID] = Field(default_factory=list, max_length=20)
    connectors: list[str] = Field(default_factory=list, max_length=20)


class ComposerOption(BaseModel):
    """可在当前身份与智能体下使用的能力。"""

    key: str
    name: str


class ComposerOptions(BaseModel):
    """服务端按实际执行权限生成的编辑器选项。"""

    skills: list[ComposerOption]
    connectors: list[ComposerOption]
    capacity: int


class ContextUsage(BaseModel):
    """按问答服务的字符预算统计，可与当前草稿相加。"""

    characters: int
    capacity: int
    can_compress: bool
    summary_version: int
    model: UUID | Literal["shared"] | None = None
    agent_profile_id: UUID | None = None


class RunCreate(BaseModel):
    """重复提交必须复用同一个幂等键。"""

    content: str = Field(min_length=1, max_length=20000)
    idempotency_key: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    selection: ComposerSelection = Field(default_factory=ComposerSelection)
    attachment_ids: list[UUID] = Field(default_factory=list, max_length=MAX_CHAT_ATTACHMENTS)

    @field_validator("content")
    @classmethod
    def clean_content(cls, value: str) -> str:
        """拒绝空问题，保留正文格式。

        Args:
            value: 原始问题。

        Returns:
            合法的原始内容。
        """
        if not value.strip():
            raise ValueError("问题不能为空")
        return value

    @field_validator("attachment_ids")
    @classmethod
    def unique_attachment_ids(cls, values: list[UUID]) -> list[UUID]:
        """保留发送顺序并拒绝重复引用同一原件。"""
        if len(values) != len(set(values)):
            raise ValueError("同一附件只能添加一次")
        return values


class ConversationView(BaseModel):
    """对话列表项。"""

    model_config = ConfigDict(from_attributes=True)
    id: UUID
    title: str
    status: str
    agent_profile_id: UUID | None = None
    created_at: datetime
    updated_at: datetime


class ConversationAgentInput(BaseModel):
    """切换对话使用的 Agent；NULL 表示内置序列助手。"""

    model_config = ConfigDict(extra="forbid")
    agent_profile_id: UUID | None = None


class ChatAttachmentView(BaseModel):
    """只公开附件名称、类型和读取状态，原件走独立授权接口。"""

    id: UUID
    filename: str
    media_type: str
    size_bytes: int
    text_available: bool
    text_truncated: bool


class MessageView(BaseModel):
    """持久化消息。"""

    model_config = ConfigDict(from_attributes=True)
    id: UUID
    conversation_id: UUID
    run_id: UUID | None
    sequence: int
    role: Literal["user", "assistant"]
    content: str
    attachments: list[ChatAttachmentView] = Field(default_factory=list)
    agent_name: str | None = None
    model: str | None = None
    selected_resources: list[str] = Field(default_factory=list)
    reports: list[ReportRef] = Field(default_factory=list)
    status: Literal["streaming", "completed", "interrupted"]
    created_at: datetime
    updated_at: datetime


class RunView(BaseModel):
    """生成尝试的公开状态。"""

    model_config = ConfigDict(from_attributes=True)
    id: UUID
    conversation_id: UUID
    status: RunStatus
    model: str
    input_sequence: int
    error_code: str | None
    error_message: str | None
    cancel_requested_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime


class RunSnapshot(BaseModel):
    """可重复覆盖的运行快照，用于查询和断线重连。"""

    run: RunView
    message: MessageView
    approval: ApprovalView | None = None


class MessagePage(BaseModel):
    """按序号递增分页，包含当前未结束运行标识。"""

    items: list[MessageView]
    title: str | None = None
    has_more: bool
    agent_profile_id: UUID | None = None
    active_run_id: UUID | None
