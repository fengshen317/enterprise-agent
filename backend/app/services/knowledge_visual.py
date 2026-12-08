"""验证隔离视觉服务返回的版面区域，不信任模型直接生成的索引文本。"""

from pathlib import Path
from time import monotonic
from typing import Any

import httpx
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field, ValidationError

_MAX_IMAGE_BYTES = 16 * 1024 * 1024
_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
_MAX_REQUEST_SECONDS = 90


class VisualParsingError(ValueError):
    """视觉服务不可用或响应不符合原图定位契约。"""


class VisualRegion(BaseModel):
    """一段可在渲染图片上复核的文字区域。"""

    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=60)
    text: str = Field(max_length=8192)
    order: int = Field(ge=0, le=1000)
    bbox: tuple[int, int, int, int]
    panel: int = Field(default=1, ge=1, le=100)
    confidence: float | None = Field(default=None, ge=0, le=1)


class VisualPage(BaseModel):
    """一个物理 PDF 页的视觉识别结果及所用模型。"""

    model_config = ConfigDict(extra="forbid")

    width: int = Field(ge=1, le=10000)
    height: int = Field(ge=1, le=10000)
    model: str = Field(min_length=1, max_length=100)
    regions: list[VisualRegion] = Field(max_length=500)


def parse_visual_response(payload: Any) -> VisualPage:
    """逐区域验证文字、顺序和坐标，阻止异常模型输出进入索引。

    Args:
        payload: 视觉服务返回的 JSON 值。

    Returns:
        已验证的页面与区域。

    Raises:
        VisualParsingError: 响应格式或区域坐标不可信。
    """
    try:
        page = VisualPage.model_validate(payload)
    except ValidationError as exc:
        raise VisualParsingError("视觉解析响应格式无效") from exc
    for region in page.regions:
        left, top, right, bottom = region.bbox
        if not (0 <= left < right <= page.width and 0 <= top < bottom <= page.height):
            raise VisualParsingError("视觉解析区域坐标超出原图")
    return page


def recognize_visual_page(image: Path, url: str, deadline: float) -> VisualPage:
    """将已渲染页面送到内部视觉服务，不向服务暴露对象存储凭据。

    Args:
        image: 本次处理的临时页面图片。
        url: 部署方配置的内部视觉服务地址。
        deadline: 当前文档 OCR 的单调时钟截止点。

    Returns:
        与输入图片像素尺寸一致的版面结果。

    Raises:
        VisualParsingError: 服务失败、超时或图片不匹配。
    """
    timeout = min(_MAX_REQUEST_SECONDS, deadline - monotonic())
    if timeout <= 0:
        raise VisualParsingError("视觉解析前已超过文档 OCR 总时限")
    try:
        content = image.read_bytes()
        if not content or len(content) > _MAX_IMAGE_BYTES:
            raise VisualParsingError("视觉解析图片超过输入限额")
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            response = client.post(url, content=content, headers={"Content-Type": "image/png"})
        response.raise_for_status()
        if len(response.content) > _MAX_RESPONSE_BYTES:
            raise VisualParsingError("视觉解析响应超过输出限额")
        page = parse_visual_response(response.json())
        with Image.open(image) as original:
            if original.size != (page.width, page.height):
                raise VisualParsingError("视觉解析尺寸与输入图片不一致")
        return page
    except (OSError, ValueError, UnidentifiedImageError, httpx.HTTPError) as exc:
        if isinstance(exc, VisualParsingError):
            raise
        raise VisualParsingError("视觉解析服务不可用或响应无法读取") from exc
