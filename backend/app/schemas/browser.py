"""只读浏览器 API 使用受限字段，页面内容不会被当作操作指令。"""

from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, Field, SecretStr, StringConstraints, field_validator, model_validator

from app.core.errors import ApplicationError

Column = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Columns = Annotated[list[Column], Field(min_length=1, max_length=20)]
Cell = Annotated[str, StringConstraints(max_length=500)]
BrowserMode = Literal["local", "cloud"]
BrowserStatus = Literal["active", "read", "closed"]


def page_url(value: str, *, redact: bool = False) -> str:
    """保留 HTTP 页面地址，回传给问答的来源移除查询和片段。"""
    if len(value) > 2048 or any(char.isspace() or char == "\\" for char in value):
        raise ApplicationError("BROWSER_INVALID_URL", "浏览器页面地址无效", 400)
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError as exc:
        raise ApplicationError("BROWSER_INVALID_URL", "浏览器页面地址无效", 400) from exc
    if url.scheme not in ("http", "https") or not url.hostname or url.username is not None or port == 0:
        raise ApplicationError("BROWSER_INVALID_URL", "浏览器页面需要有效的 HTTP(S) 地址", 400)
    return url._replace(query="", fragment="").geturl() if redact else url.geturl()


def page_origin(value: str) -> tuple[str, str | None, int]:
    """规范化端口，比较目标站点时避免字符串前缀匹配。"""
    url = urlsplit(page_url(value))
    return url.scheme, url.hostname, url.port or (443 if url.scheme == "https" else 80)


class BrowserColumns(BaseModel):
    """限定精确字段名称和读取边界。"""

    columns: Columns

    @field_validator("columns")
    @classmethod
    def unique_columns(cls, columns: list[str]) -> list[str]:
        """确保结果的列顺序和读取要求能一一对应。"""
        if len(columns) != len(set(columns)):
            raise ValueError("请移除重复列")
        return columns


class BrowserSnapshot(BrowserColumns):
    """仅保存用户授权读取的表格字段。"""

    url: str = Field(max_length=2048)
    title: str = Field(max_length=240)
    rows: list[list[Cell]] = Field(max_length=100)

    @model_validator(mode="after")
    def consistent_rows(self) -> "BrowserSnapshot":
        """限制文本总量且拒绝列错位。"""
        if any(len(row) != len(self.columns) for row in self.rows):
            raise ValueError("读取结果的字段数量不一致")
        if sum(len(cell) for row in self.rows for cell in row) > 20000:
            raise ValueError("读取结果超过 20000 字符")
        return self


class BrowserResult(BrowserSnapshot):
    """供当前工作空间内的读取者使用的一次结果。"""

    id: UUID
    mode: BrowserMode
    created_at: datetime


class BrowserAvailability(BaseModel):
    """当前部署端提供的浏览器模式。"""

    local_enabled: bool
    cloud_enabled: bool


class BrowserPairingView(BaseModel):
    """仅在创建时返回配对码明文。"""

    code: str
    expires_at: datetime


class BrowserClaim(BaseModel):
    """扩展拿到一次性码以后请求设备凭据。"""

    code: SecretStr
    name: str = Field(min_length=1, max_length=100)


class BrowserDeviceReceipt(BaseModel):
    """配对完成后交给扩展保存的凭据。"""

    device_id: UUID
    token: str


class BrowserCloudStart(BrowserColumns):
    """用户确认后选择云端目标及是否保留登录。"""

    url: str = Field(max_length=2048)
    account: str | None = Field(default=None, min_length=1, max_length=128)
    reuse: bool = False

    @model_validator(mode="after")
    def account_for_login_state(self) -> "BrowserCloudStart":
        """绑定已记住的登录态时必须能核对外部账号。"""
        if self.reuse and not self.account:
            raise ValueError("保存登录状态前需要填写测试站点账号")
        if self.account:
            self.account = self.account.strip()
            if not self.account:
                raise ValueError("测试站点账号不能为空")
        return self


class BrowserCloudView(BaseModel):
    """只回传显示云会话所需的状态。"""

    id: UUID
    url: str
    title: str = Field(max_length=240)
    status: BrowserStatus


class BrowserClick(BaseModel):
    """浏览器接管的鼠标位置，以流画面相对坐标传递。"""

    kind: Literal["click"]
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)


class BrowserKey(BaseModel):
    """接管期间只接受用于登录的常见导航按键。"""

    kind: Literal["key"]
    key: Literal[
        "Enter", "Tab", "Shift+Tab", "Backspace", "Delete", "Escape",
        "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End", "ControlOrMeta+A",
    ]


class BrowserText(BaseModel):
    """接管时用户输入的文本，不参加诊断记录。"""

    kind: Literal["text"]
    text: SecretStr = Field(max_length=1024)


BrowserInput = Annotated[BrowserClick | BrowserKey | BrowserText, Field(discriminator="kind")]
