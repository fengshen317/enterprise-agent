"""保存原件提取后的有序元素，供不同分块策略复用。"""

from typing import Any, Literal

from pydantic import BaseModel, Field


class DocumentBlock(BaseModel):
    """正文、表格或图像证据单元及原文位置。"""

    text: str
    positions: list[dict[str, Any]]
    group: int | None = None
    context: str = ""
    range_key: str = ""
    heading: int | None = None
    table_rows: list[list[str]] | None = None


class DocumentIR(BaseModel):
    """每个解析批次独立保存，禁止不同版本的元素交叉使用。"""

    version: Literal[1] = 1
    extension: str = ""
    blocks: list[DocumentBlock] = Field(default_factory=list)
    diagnostics: dict[str, Any] = Field(default_factory=dict)
    structured: bool = False
    parent_limit: int = 1500
    size: int = 512
    overlap: int = 64
    options: dict[str, Any] | None = None
