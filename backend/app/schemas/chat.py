"""问答接口契约，禁止返回模型凭证与内部异常。"""

from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from app.schemas.approval import ApprovalView
from app.schemas.chat_memory import MemoryChoice, MemoryReference
from app.schemas.model_profiles import ModelSelection
from app.schemas.report import ReportRef

RunStatus = Literal["pending", "running", "completed", "failed", "cancelled"]
ConversationStatus = Literal["active", "archived"]
MAX_CHAT_ATTACHMENTS = 4
MAX_CLARIFICATION_OPTIONS = 8
ClarificationOption = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class ClarificationRequest(BaseModel):
    """定义模型发起的单个澄清问题和允许选择的答案。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=500)
    reason: str = Field(default="", max_length=500)
    mode: Literal["single", "multiple", "text"] = "text"
    options: list[ClarificationOption] = Field(default_factory=list, max_length=MAX_CLARIFICATION_OPTIONS)
    exclusive_options: list[ClarificationOption] = Field(default_factory=list, max_length=MAX_CLARIFICATION_OPTIONS)

    @model_validator(mode="after")
    def validate_choices(self) -> Self:
        """避免给用户展示无法提交或语义重复的选项。"""
        choices = set(self.options)
        if len(choices) != len(self.options) or (self.mode != "text" and len(choices) < 2):
            raise ValueError("选择题至少需要两个互不重复的选项")
        if self.mode == "text" and choices:
            raise ValueError("文本题不能包含选项")
        exclusive = set(self.exclusive_options)
        if (len(exclusive) != len(self.exclusive_options) or exclusive - choices
                or (exclusive and self.mode != "multiple")):
            raise ValueError("互斥项必须来自多选题的选项且不重复")
        return self


class ClarificationAnswer(BaseModel):
    """用户可同时勾选和补充，也可以只提交自定义文字。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question_id: UUID
    selected_options: list[ClarificationOption] = Field(default_factory=list, max_length=MAX_CLARIFICATION_OPTIONS)
    text: str = Field(default="", max_length=4000)

    @model_validator(mode="after")
    def validate_answer(self) -> Self:
        """空白回复或同一选择的重复提交不能触发模型续答。"""
        if not self.selected_options and not self.text:
            raise ValueError("请选择选项或填写补充说明")
        if len(set(self.selected_options)) != len(self.selected_options):
            raise ValueError("不能重复选择同一选项")
        return self


class BrowserTaskClarification(ClarificationRequest):
    """浏览器连接器创建的询问，任务标识只由服务端绑定。"""

    browser_task_id: UUID


class ClarificationView(ClarificationRequest):
    """可从 Run 快照及助手历史消息还原的询问卡片。"""

    id: UUID
    status: Literal["pending", "answered", "dismissed"] = "pending"
    selected_options: list[str] = Field(default_factory=list)
    answer_text: str = ""
    browser_task_id: UUID | None = None


class ConversationCreate(BaseModel):
    """创建本地对话的输入。"""

    title: str = Field(default="新对话", min_length=1, max_length=200)
    agent_profile_id: UUID | None = None
    project_id: UUID | None = None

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
    model: ModelSelection | None = None
    knowledge_base_id: UUID | None = None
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
    knowledge_available: bool


class ContextUsage(BaseModel):
    """按问答服务的字符预算统计，可与当前草稿相加。"""

    characters: int
    capacity: int
    can_compress: bool
    summary_version: int
    model: ModelSelection | None = None
    agent_profile_id: UUID | None = None


class RunCreate(BaseModel):
    """重复提交必须复用同一个幂等键。"""

    content: str = Field(min_length=1, max_length=20000)
    idempotency_key: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    knowledge_base_id: UUID | None = None
    selection: ComposerSelection = Field(default_factory=ComposerSelection)
    attachment_ids: list[UUID] = Field(default_factory=list, max_length=MAX_CHAT_ATTACHMENTS)
    clarification_answer: ClarificationAnswer | None = None
    regenerate_from: UUID | None = None
    memory: MemoryChoice = Field(default_factory=MemoryChoice)

    @model_validator(mode="after")
    def check_regeneration(self) -> Self:
        """重答只允许更换模型，不能混入补件、澄清或新的工具选择。"""
        if self.regenerate_from and (
            self.clarification_answer or self.knowledge_base_id or self.memory != MemoryChoice()
            or self.selection.model_dump(exclude_defaults=True, exclude={"model"})
        ):
            raise ValueError("重新生成仅支持选择模型")
        return self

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


class MessageExecution(BaseModel):
    """供网页还原本轮时长、输入消息和澄清链的公开字段。"""

    continued_from: UUID | None
    input_sequence: int
    started_at: datetime | None
    finished_at: datetime | None
    has_activity: bool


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
    execution: MessageExecution | None = None
    regenerated_from: UUID | None = None
    can_regenerate: bool = False
    memory_refs: list[MemoryReference] = Field(default_factory=list)
    memory_skipped: Literal["paused", "excluded", "budget"] | None = None
    clarification: ClarificationView | None = None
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
    clarification: ClarificationView | None = None


class MessagePage(BaseModel):
    """按序号递增分页，包含当前未结束运行标识。"""

    items: list[MessageView]
    title: str | None = None
    project_id: UUID | None = None
    project_name: str | None = None
    has_more: bool
    agent_profile_id: UUID | None = None
    active_run_id: UUID | None
