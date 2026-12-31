"""问答到执行器之间使用固定的浏览器任务协议。"""

from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.errors import ApplicationError
from app.schemas.browser import BrowserMode, BrowserSnapshot, Column, page_url

BROWSER_TASK_TOOL = "run_browser_task"
BROWSER_CONNECTOR_KEY = "browser"
MAX_BROWSER_FIELDS = 20
BrowserOperation = Literal["overview", "read", "fill_preview", "workflow"]
MAX_OVERVIEW_TEXT = 8000
MAX_OVERVIEW_TABLES = 10
MAX_OVERVIEW_HEADER_TEXT = 4000
BrowserTaskStatus = Literal["choose_mode", "waiting_device", "waiting_cloud", "completed", "cancelled"]
BrowserTaskBlocker = Literal["login_required", "permission_denied", "page_unavailable"]


class BrowserField(BaseModel):
    """保留用户实际给出的拟填值和对应表单标签。"""

    model_config = ConfigDict(extra="forbid")
    label: Column
    value: str = Field(max_length=500)


class BrowserPageAction(BaseModel):
    """模型提出的动作只引用刚看到的查询控件。"""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["click", "filter"]
    label: str = Field(min_length=1, max_length=100)
    value: str | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def validate_value(self) -> Self:
        """查询筛选需要输入值，点按只接收控件标签。"""
        if (self.kind == "filter") != (self.value is not None):
            raise ValueError("输入值仅用于查询筛选")
        return self


class BrowserTaskArgs(BaseModel):
    """模型可提出的只读表格或表单预览计划。"""

    model_config = ConfigDict(extra="forbid")
    url: str | None = Field(default=None, min_length=1, max_length=2048)
    operation: BrowserOperation = "overview"
    columns: list[Column] = Field(default_factory=list, max_length=MAX_BROWSER_FIELDS)
    fields: list[BrowserField] = Field(default_factory=list, max_length=MAX_BROWSER_FIELDS)
    action: BrowserPageAction | None = None
    table_focus: list[Column] = Field(default_factory=list, max_length=6)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str | None) -> str | None:
        """在执行前拒绝不可用的地址，允许工具纠正输入。"""
        if value is None:
            return None
        try:
            return page_url(value)
        except ApplicationError as exc:
            raise ValueError("请提供有效的 HTTP(S) 网页地址") from exc

    @model_validator(mode="after")
    def validate_operation(self) -> Self:
        """使计划只包含可验证的一种行为和唯一字段。"""
        if self.operation == "read" and not self.columns and not self.fields:
            self.operation = "overview"
        if (self.operation == "overview" and (self.columns or self.fields)) or (
            self.operation == "read" and self.fields
        ):
            raise ValueError("页面概览无需列名或拟填值，指定列读取只接受列名")
        if self.operation == "fill_preview" and (not self.fields or self.columns):
            raise ValueError("填表预览需要指定字段和值")
        if self.operation == "workflow" and (self.columns or self.fields):
            raise ValueError("多步读取由页面观察返回可见表格")
        if (self.action is not None or self.table_focus) and self.operation != "workflow":
            raise ValueError("查询控件动作与关注列只用于多步读取")
        if self.url is None and self.operation != "workflow":
            raise ValueError("需要提供目标网页地址")
        if len(set(self.columns)) != len(self.columns) or (
            len({field.label for field in self.fields}) != len(self.fields)
        ):
            raise ValueError("字段名称必须唯一")
        return self


class BrowserFormPreview(BaseModel):
    """核实网页字段后返回拟填值。"""

    url: str = Field(min_length=1, max_length=2048)
    title: str = Field(max_length=240)
    fields: Annotated[list[BrowserField], Field(min_length=1, max_length=MAX_BROWSER_FIELDS)]


class BrowserPageOverview(BaseModel):
    """读取可见正文和分表表头，不采集表单输入值或表格数据行。"""

    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=2048)
    title: str = Field(max_length=240)
    text: str = Field(max_length=MAX_OVERVIEW_TEXT)
    table_headers: list[Annotated[list[Column], Field(min_length=1, max_length=MAX_BROWSER_FIELDS)]] = Field(
        max_length=MAX_OVERVIEW_TABLES,
    )
    truncated: bool

    @model_validator(mode="after")
    def validate_content(self) -> Self:
        """限制所有表头文本总量，避免异常页面塞满续答上下文。"""
        if sum(len(header) for table in self.table_headers for header in table) > MAX_OVERVIEW_HEADER_TEXT:
            raise ValueError("页面表头超出读取长度限制")
        if not (self.title.strip() or self.text.strip() or self.table_headers):
            raise ValueError("页面暂无可读内容")
        return self


class BrowserFilterOption(BaseModel):
    """呈现页面上的筛选选项。"""

    label: str = Field(max_length=100)
    value: str = Field(max_length=100)


class BrowserPageControl(BrowserPageAction):
    """页面控件可带有当前的筛选值及选项。"""

    options: list[BrowserFilterOption] | None = Field(default=None, max_length=40)

    @model_validator(mode="after")
    def validate_value(self) -> Self:
        """读取状态时允许站点尚未选择筛选项。"""
        return self


class BrowserWorkflowTable(BaseModel):
    """限制每一页回传的可见表格数据。"""

    columns: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(min_length=1, max_length=20)
    rows: list[list[Annotated[str, Field(max_length=100)]]] = Field(max_length=100)
    truncated: bool

    @model_validator(mode="after")
    def match_columns(self) -> Self:
        """校验每行与表头一一对应。"""
        if any(len(row) != len(self.columns) for row in self.rows):
            raise ValueError("页面数据行与表头不匹配")
        return self


class BrowserWorkflowState(BaseModel):
    """传给模型的可见控件和业务数据，凭据由浏览器持有。"""

    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=2048)
    title: str = Field(max_length=300)
    controls: list[BrowserPageControl] = Field(max_length=80)
    tables: list[BrowserWorkflowTable] = Field(max_length=4)
    available_headers: list[list[Annotated[str, Field(max_length=100)]]] = Field(default_factory=list, max_length=12)
    step_issue: Literal["control_changed", "action_unconfirmed"] | None = None


BrowserTaskResult = BrowserSnapshot | BrowserFormPreview | BrowserPageOverview | BrowserWorkflowState


class BrowserTaskView(BaseModel):
    """问答卡片从持久化记录恢复执行进度。"""

    id: UUID
    url: str
    operation: BrowserOperation
    mode: BrowserMode | None = None
    status: BrowserTaskStatus
    cloud_session_id: UUID | None = None
    result: BrowserTaskResult | None = None
    local_enabled: bool
    cloud_enabled: bool
    message: str = ""
    blocker: BrowserTaskBlocker | None = None
    browserskill: bool = False
    tab_choices: dict[str, str] = Field(default_factory=dict)
    tab_status: Literal["borrowed", "returned", "fallback", "unconfirmed"] | None = None
    confirm_action: str = ""
    dispatched: bool = False


class BrowserDeviceTask(BrowserTaskArgs):
    """已配对设备只领取当前目标页的具体动作。"""

    id: UUID
    url: str = Field(min_length=1, max_length=2048)
    workflow_id: UUID | None = None
    workflow_step: int | None = None


class BrowserTaskModeIn(BaseModel):
    """用户亲自在卡片上选择执行位置。"""

    model_config = ConfigDict(extra="forbid")
    mode: BrowserMode


class BrowserTaskDefer(BaseModel):
    """扩展只上报需要人为处理的原因，避免带回跳转后的隐私地址。"""

    model_config = ConfigDict(extra="forbid")
    reason: Literal["navigation", "page_not_ready", "login_required", "permission_denied"]


class BrowserDeviceCapability(BaseModel):
    """旧版扩展只能领取其支持的任务，新版显式声明页面概览能力。"""

    overview_supported: bool = False
    workflow_supported: bool = False
    resume_login: bool = False
    bind_url: str | None = Field(default=None, min_length=1, max_length=2048)


class BrowserDeviceTarget(BrowserDeviceCapability):
    """扩展使用浏览器返回的真实标签页地址匹配任务。"""

    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=2048)


class BrowserDeviceView(BaseModel):
    """设备管理仅展示配对信息。"""

    id: UUID
    name: str
    expires_at: datetime
