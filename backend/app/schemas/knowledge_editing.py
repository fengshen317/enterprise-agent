"""在线编辑公开请求和编辑器接口契约。"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.knowledge_editing import DraftStatus


class DraftInput(BaseModel):
    """选用同库版本、上传的 Word 或 Excel 原件，或从空白模板起草。"""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=250)
    source_document_id: UUID | None = None
    folder_id: UUID | None = None
    change_summary: str = Field(default="", max_length=1000)


class DraftCollaboratorsInput(BaseModel):
    """设置工作稿可加入编辑的其他成员。"""

    model_config = ConfigDict(extra="forbid")

    user_ids: list[UUID] = Field(max_length=100)


class DraftEpochInput(BaseModel):
    """以客户端已知编辑代次操作工作稿。"""

    model_config = ConfigDict(extra="forbid")

    epoch: int = Field(ge=1)


class DraftFreezeInput(DraftEpochInput):
    """结束会话并把最终文件保存成候选版本。"""

    change_summary: str | None = Field(default=None, max_length=1000)


class DraftRebaseInput(DraftEpochInput):
    """确认与此工作稿比较过的现行版本。"""

    base_document_id: UUID


class DraftMember(BaseModel):
    """拥有协作资格的可选择成员。"""

    user_id: UUID
    display_name: str


class DraftView(BaseModel):
    """仅包含调用者可见的工作稿信息。"""

    id: UUID
    kb_id: UUID
    folder_id: UUID | None = None
    name: str
    source_document_id: UUID | None
    root_document_id: UUID | None
    base_document_id: UUID | None
    status: DraftStatus
    epoch: int
    document_id: UUID | None
    collaborator_ids: list[UUID]
    owner_user_id: UUID
    updated_at: datetime
    saved_at: datetime
    error: str
    change_summary: str
    eligible_collaborators: list[DraftMember] = Field(default_factory=list)


class DraftList(BaseModel):
    """调用者可操作的工作稿及文档服务可用性。"""

    items: list[DraftView]
    editor_available: bool


class EditorSession(BaseModel):
    """初始化 ONLYOFFICE 组件所需的配置。"""

    editor_url: str
    config: dict[str, Any]
    epoch: int


class OfficeComparison(BaseModel):
    """只读编辑器配置及用来选择新版的比较命令。"""

    editor_url: str
    config: dict[str, Any]
    comparison: dict[str, Any]
    saved_at: datetime | None = None


class EditorCallback(BaseModel):
    """文档服务签名封装中的受支持保存事件。"""

    key: str = Field(min_length=1, max_length=128)
    status: int
    url: str | None = Field(default=None, max_length=4096)
    users: list[str] = Field(default_factory=list, max_length=100)
