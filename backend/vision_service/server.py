"""用常驻视觉 OCR 模型把页面像素转成可定位的文字区域。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from typing import Any, cast

from fastapi import FastAPI, HTTPException, Request
from PIL import Image, ImageOps, UnidentifiedImageError

_MAX_IMAGE_BYTES = 16 * 1024 * 1024
_MAX_IMAGE_PIXELS = 24_000_000
_MAX_REGIONS = 500
_MIN_CONFIDENCE = 0.50
_MIN_DARK_FRACTION = 0.06
_SAMPLE_STEP = 24
_MIN_PANEL_HEIGHT = 350

@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """启动时加载权重，使健康检查只在模型可推理后通过。"""
    await asyncio.to_thread(_model)
    yield


app = FastAPI(title="知识库视觉解析服务", docs_url=None, redoc_url=None, lifespan=lifespan)
_inference_lock = asyncio.Lock()


def split_panels(image: Image.Image) -> list[tuple[int, int]]:
    """只在长图存在明显横向拼接边界时切段，普通页面保留原样。

    Args:
        image: 已统一方向的 RGB 页面图像。

    Returns:
        各逻辑区域在原图上的纵向半开区间。
    """
    width, height = image.size
    if height < width * 1.55:
        return [(0, height)]
    sample_x = range(0, width, _SAMPLE_STEP)
    white: list[float] = []
    for y in range(height):
        count = 0
        for x in sample_x:
            red, green, blue = cast(tuple[int, int, int], image.getpixel((x, y)))
            if min(red, green, blue) > 225 and max(red, green, blue) - min(red, green, blue) < 25:
                count += 1
        white.append(count / len(sample_x))
    minimum = max(_MIN_PANEL_HEIGHT, int(width * 0.38))
    boundaries: list[int] = []
    for y in range(minimum, height - minimum):
        if white[y] < 0.9 or white[y - 1] >= 0.4 or min(white[y : y + 4]) < 0.8:
            continue
        if boundaries and y - boundaries[-1] < minimum:
            continue
        boundaries.append(y)
    if not boundaries:
        return [(0, height)]
    edges = [0, *boundaries, height]
    if any(end - start < minimum for start, end in zip(edges, edges[1:], strict=False)):
        return [(0, height)]
    return list(zip(edges, edges[1:], strict=False))


def _dark_fraction(image: Image.Image, box: tuple[int, int, int, int]) -> float:
    """在浅底区域剔除浅色水印，深色标题区由原始对比度保留。"""
    crop = ImageOps.grayscale(image.crop(box))
    pixels = crop.tobytes()
    if not pixels:
        return 0.0
    return sum(value < 160 for value in pixels) / len(pixels)


@lru_cache(maxsize=1)
def _model() -> Any:
    """只在视觉服务进程内加载模型，避免知识库 API 持有模型权重。"""
    from paddleocr import PaddleOCR  # type: ignore[import-not-found]

    return PaddleOCR(
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_textline_orientation=False,
        text_detection_model_name="PP-OCRv5_mobile_det",
        text_recognition_model_name="PP-OCRv5_mobile_rec",
        enable_mkldnn=False,
        cpu_threads=4,
    )


def parse_image(image: Image.Image) -> dict[str, object]:
    """逐段识别并还原到物理页坐标，保留模型原始置信度。

    Args:
        image: 已验证尺寸的 RGB 页面。

    Returns:
        与知识库工作进程约定的版本化区域 JSON。
    """
    model = _model()
    width, height = image.size
    regions: list[dict[str, object]] = []
    with TemporaryDirectory(prefix="knowledge-vision-") as directory:
        for panel, (top, bottom) in enumerate(split_panels(image), 1):
            crop = image.crop((0, top, width, bottom))
            path = Path(directory) / f"panel-{panel}.png"
            crop.save(path)
            predictions = list(model.predict(input=str(path)))
            if not predictions:
                continue
            result = predictions[0].json
            data = result.get("res", result)
            texts = data.get("rec_texts", [])
            scores = data.get("rec_scores", [])
            boxes = data.get("rec_boxes", [])
            if not (len(texts) == len(scores) == len(boxes)):
                continue
            candidates: list[tuple[str, float, tuple[int, int, int, int]]] = []
            for raw_text, raw_score, raw_box in zip(texts, scores, boxes, strict=True):
                text = str(raw_text).strip()
                score = float(raw_score)
                if not text or score < _MIN_CONFIDENCE or len(text) > 8192 or len(raw_box) != 4:
                    continue
                left, y0, right, y1 = map(int, raw_box)
                if not (0 <= left < right <= width and 0 <= y0 < y1 <= bottom - top):
                    continue
                box = (left, y0, right, y1)
                # 浅底水印的 OCR 置信度也可能很高，因此还要看原图笔画深度。
                if _dark_fraction(crop, box) < _MIN_DARK_FRACTION:
                    continue
                candidates.append((text, score, box))
            if not candidates:
                continue
            heights = [box[3] - box[1] for _, _, box in candidates]
            median_height = median(heights)
            toc = any("目录" in text and len(text) <= 12 for text, _, _ in candidates)
            candidates.sort(key=lambda item: (item[2][1], item[2][0]))
            for order, (text, score, box) in enumerate(candidates, 1):
                left, y0, right, y1 = box
                if toc:
                    label = "table_of_contents"
                elif panel == 1 and y0 < (bottom - top) * 0.16 and left < width * 0.3:
                    label = "header_image"
                elif y0 > (bottom - top) * 0.9 and left > width * 0.75:
                    label = "footer_image"
                elif text.isdecimal():
                    label = "number"
                elif y1 - y0 > median_height * 1.3 and len(text) >= 4:
                    label = "doc_title" if panel == 1 else "paragraph_title"
                else:
                    label = "text"
                regions.append({
                    "label": label, "text": text, "order": order, "panel": panel,
                    "bbox": [left, top + y0, right, top + y1], "confidence": score,
                })
                if len(regions) >= _MAX_REGIONS:
                    break
            if len(regions) >= _MAX_REGIONS:
                break
    return {"width": width, "height": height, "model": "PP-OCRv5_mobile+panel-v1", "regions": regions}


@app.get("/models")
async def models() -> dict[str, list[dict[str, str]]]:
    """公开与解析结果一致的固定模型，不在发现阶段加载权重。"""
    return {"data": [{"id": "PP-OCRv5_mobile+panel-v1", "type": "layout_ocr"}]}


@app.get("/health")
async def health() -> dict[str, str]:
    """供容器编排确认服务进程可用；模型推理仍需样本测试。"""
    return {"status": "ok"}


@app.post("/parse")
async def parse(request: Request) -> dict[str, object]:
    """只接收受限尺寸的页面图像，串行运行本地模型。"""
    content = bytearray()
    async for part in request.stream():
        content.extend(part)
        if len(content) > _MAX_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="页面图像超过限额")
    try:
        with Image.open(BytesIO(content)) as original:
            if original.width * original.height > _MAX_IMAGE_PIXELS:
                raise HTTPException(status_code=413, detail="页面像素超过限额")
            image = original.convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="页面图像无法读取") from exc
    async with _inference_lock:
        return await asyncio.to_thread(parse_image, image)
