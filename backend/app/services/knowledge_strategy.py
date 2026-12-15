"""可版本化的分块策略，试解析与入库共享，生成线索不混入原文。"""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ChunkOptions(BaseModel):
    """显式启用新策略的知识库才添加检索线索。"""

    model_config = ConfigDict(extra="forbid", frozen=True)
    boundary: Literal["section", "step", "paragraph", "project"] = "section"
    image_sentences: int = Field(default=0, ge=0, le=2)
    table_sentences: int = Field(default=0, ge=0, le=2)
    keywords: bool = False
    questions: bool = False


_STEP = re.compile(
    r"^(?:步骤[一二三四五六七八九十\d]+|\d+(?:\.\d+)*[、.．)）\s]|[（(]\d+[）)]|[一二三四五六七八九十]+、)"
)
_PROJECT = re.compile(r"^(?:项目名称|项目[一二三四五六七八九十\d]+|.{0,30}20\d\d[./年-]\d{1,2}.*(?:至今|[-–—~至]))")


def new_unit(options: ChunkOptions | None, text: str) -> bool:
    """显式步骤与项目起点优先于剩余字符预算。"""
    if not options:
        return False
    return (options.boundary == "paragraph"
            or options.boundary == "step" and bool(_STEP.match(text))
            or options.boundary == "project" and bool(_PROJECT.match(text)))
