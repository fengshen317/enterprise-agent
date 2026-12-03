"""问答到执行器之间使用固定的浏览器任务协议。"""

from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.browser import BrowserMode, BrowserSnapshot, Column

BROWSER_TASK_TOOL = "run_browser_task"
BROWSER_CONNECTOR_KEY = "browser"
MAX_BROWSER_FIELDS = 20
BrowserOperation = Literal["read", "fill_preview"]
BrowserTaskStatus = Literal["choose_mode", "waiting_device", "waiting_cloud", "completed", "cancelled"]


class BrowserField(BaseModel):
    """保留用户实际给出的拟填值和对应表单标签。"""

    model_config = ConfigDict(extra="forbid")
    label: Column
    value: str = Field(max_length=500)


class BrowserTaskArgs(BaseModel):
    """模型可提出的只读表格或表单预览计划。"""

    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=2048)
    operation: BrowserOperation
    columns: list[Column] = Field(default_factory=list, max_length=MAX_BROWSER_FIELDS)
    fields: list[BrowserField] = Field(default_factory=list, max_length=MAX_BROWSER_FIELDS)

    @model_validator(mode="after")
    def validate_operation(self) -> Self:
        """使计划只包含可验证的一种行为和唯一字段。"""
        if self.operation == "read" and (not self.columns or self.fields):
            raise ValueError("读取任务需要指定列名")
        if self.operation == "fill_preview" and (not self.fields or self.columns):
            raise ValueError("填表预览需要指定字段和值")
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


BrowserTaskResult = BrowserSnapshot | BrowserFormPreview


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


class BrowserDeviceTask(BrowserTaskArgs):
    """已配对设备只领取当前目标页的具体动作。"""

    id: UUID


class BrowserTaskModeIn(BaseModel):
    """用户亲自在卡片上选择执行位置。"""

    model_config = ConfigDict(extra="forbid")
    mode: BrowserMode


class BrowserTaskDefer(BaseModel):
    """扩展只上报需要人为处理的原因，避免带回跳转后的隐私地址。"""

    model_config = ConfigDict(extra="forbid")
    reason: Literal["navigation", "page_not_ready"]


class BrowserDeviceTarget(BaseModel):
    """扩展使用浏览器返回的真实标签页地址匹配任务。"""

    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=2048)


class BrowserDeviceView(BaseModel):
    """设备管理仅展示配对信息。"""

    id: UUID
    name: str
    expires_at: datetime
