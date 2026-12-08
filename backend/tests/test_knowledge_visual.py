"""视觉解析响应与 PDF 区域分块的契约测试。"""

from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from app.services import knowledge_parsing
from app.services.knowledge_parsing import parse_knowledge_document
from app.services.knowledge_visual import VisualPage, VisualParsingError, parse_visual_response, recognize_visual_page


def test_visual_response_rejects_out_of_bounds_regions() -> None:
    """拒绝越界区域，避免前端引用到错误的原图位置。"""
    payload = {"width": 100, "height": 200, "model": "layout-v1", "regions": [
        {"label": "text", "text": "正文", "order": 1, "bbox": [10, 10, 110, 30]},
    ]}
    with pytest.raises(VisualParsingError, match="坐标"):
        parse_visual_response(payload)


def test_visual_response_rejects_wrong_image_size(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """即使返回框在自身范围内，也不能接受与真实渲染页不一致的尺寸。"""
    import httpx

    image = tmp_path / "page.png"
    Image.new("RGB", (100, 200), "white").save(image)
    payload = {"width": 200, "height": 200, "model": "layout-v1", "regions": []}

    class FakeClient:
        """模拟内部服务响应，验证适配器的尺寸校验。"""

        def __init__(self, **kwargs: object) -> None:
            """保留与 httpx.Client 一致的构造入口。"""

        def __enter__(self) -> "FakeClient":
            """进入同步客户端作用域。"""
            return self

        def __exit__(self, *args: object) -> None:
            """退出同步客户端作用域。"""

        def post(self, *args: object, **kwargs: object) -> httpx.Response:
            """返回合法但尺寸错误的 JSON。"""
            return httpx.Response(200, json=payload, request=httpx.Request("POST", "http://vision/parse"))

    monkeypatch.setattr(httpx, "Client", FakeClient)
    with pytest.raises(VisualParsingError, match="尺寸"):
        recognize_visual_page(image, "http://vision/parse", float("inf"))


def test_visual_chunk_limits_long_region() -> None:
    """一个 OCR 区域超过上限时仍分块，并且每块能回到原图。"""
    page = parse_visual_response({"width": 100, "height": 200, "model": "layout-v1", "regions": [
        {"label": "text", "text": "长段文字。" * 200, "order": 1, "bbox": [5, 10, 95, 80]},
    ]})
    chunks = list(knowledge_parsing._visual_pdf_chunks(page, {"kind": "pdf", "page": 1}, ""))
    assert len(chunks) > 1
    assert all(len(chunk.text) <= 512 for chunk in chunks)
    assert all(chunk.positions[0]["bbox"] == [5, 10, 95, 80] for chunk in chunks)


def test_visual_pdf_keeps_reading_order_and_source_boxes(monkeypatch: pytest.MonkeyPatch) -> None:
    """目录与正文分块，引用仍指向真实 PDF 第 1 页。"""
    output = BytesIO()
    with Image.new("RGB", (100, 200), "white") as image:
        image.save(output, format="PDF")
    page = parse_visual_response({"width": 100, "height": 200, "model": "layout-v1", "regions": [
        {"label": "text", "text": "第一项", "order": 4, "bbox": [50, 130, 95, 150]},
        {"label": "paragraph_title", "text": "事件分析", "order": 3, "bbox": [50, 110, 90, 125]},
        {"label": "table_of_contents", "text": "报告目录", "order": 2, "bbox": [10, 60, 80, 80]},
        {"label": "doc_title", "text": "报告封面", "order": 1, "bbox": [10, 10, 80, 30]},
        {"label": "text", "text": "第二项", "order": 5, "bbox": [50, 155, 95, 175]},
    ]})

    def fake_render(*args: object) -> Path:
        """测试只关注视觉解析返回的区域，不依赖本机 Poppler。"""
        image = Path(args[1]).parent / "page.png"
        image.write_bytes(b"image")
        return image

    def fake_visual(image: Path, url: str, deadline: float) -> VisualPage:
        """视觉服务只接收已渲染的图片，不读取 MinIO 原件。"""
        assert image.read_bytes() == b"image"
        assert url == "http://vision:8000/parse"
        assert deadline > 0
        return page

    monkeypatch.setattr(knowledge_parsing, "_render_pdf_page", fake_render)
    monkeypatch.setattr(knowledge_parsing, "recognize_visual_page", fake_visual)
    chunks = parse_knowledge_document(
        "扫描.pdf", output.getvalue(), tesseract_command="ocr", pdftoppm_command="render",
        visual_service_url="http://vision:8000/parse",
    )
    assert len(chunks) == 2
    assert chunks[0].text == "报告封面"
    assert chunks[1].text == "事件分析\n第一项\n第二项"
    assert [position["page"] for chunk in chunks for position in chunk.positions] == [1, 1, 1, 1]
    assert chunks[1].positions[0]["bbox"] == [50, 110, 90, 125]
    assert all(position["ocr_source"] == "vision" for chunk in chunks for position in chunk.positions)


def test_visual_service_failure_falls_back_to_existing_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    """视觉服务异常时沿用原有 OCR，避免把暂时不可用当作空文档。"""
    output = BytesIO()
    Image.new("RGB", (100, 200), "white").save(output, format="PDF")

    def fake_render(*args: object) -> Path:
        """为两条识别路径提供同一临时页面。"""
        image = Path(args[1]).parent / "page.png"
        image.write_bytes(b"image")
        return image

    def failed_vision(*args: object) -> VisualPage:
        """模拟视觉模型异常。"""
        raise VisualParsingError("视觉服务暂不可用")

    def fallback(*args: object) -> str:
        """模拟现有识别器返回有效正文。"""
        return "回退识别正文"

    monkeypatch.setattr(knowledge_parsing, "_render_pdf_page", fake_render)
    monkeypatch.setattr(knowledge_parsing, "recognize_visual_page", failed_vision)
    monkeypatch.setattr(knowledge_parsing, "_recognize_image", fallback)
    chunks = parse_knowledge_document(
        "扫描.pdf", output.getvalue(), tesseract_command="ocr", pdftoppm_command="render",
        visual_service_url="http://vision:8000/parse",
    )
    assert [chunk.text for chunk in chunks] == ["回退识别正文"]
