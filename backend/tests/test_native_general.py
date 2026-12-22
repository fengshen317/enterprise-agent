"""通用引擎必须保持原文、真实位置和原库配置兼容。"""

from pathlib import Path

import pytest

from app.services import knowledge_general as general
from app.services.knowledge_parsing import parse_knowledge_document
from app.services.knowledge_strategy import ChunkOptions


def test_general_sentences(monkeypatch: pytest.MonkeyPatch) -> None:
    """软目标应在句末断开，保留长句和真实行号。"""
    if not (general.assets() / "cl100k_base.tiktoken").is_file():
        monkeypatch.setattr(general, "tokens", len)
    sentence = "核对来料记录与检验报告。" * 20
    options = ChunkOptions(token_target=64)
    chunks = parse_knowledge_document("a.txt", sentence.encode(), chunk_options=options, long_span_overlap_characters=0)
    assert len(chunks) > 1
    assert "".join(c.text for c in chunks) == sentence
    assert all(c.text.endswith("。") and c.positions[0]["line_start"] == 1 for c in chunks)
    assert len(parse_knowledge_document("a.txt", sentence.encode())) == 1


def test_native_regions() -> None:
    """整页标题先读，左右栏各自连续，表格的空格不能串列。"""
    from app.services.knowledge_deepdoc import Region, cells, reading_order

    left = Region(1, (0, 0.5, 0.4, 0.9))
    right = Region(1, (0.6, 0.3, 1, 0.7))
    top = Region(0, (0, 0, 1, 0.2))
    assert reading_order([right, left, top]) == [top, left, right]
    grid = [Region(2, (0, 0, 1, 0.5)), Region(2, (0, 0.5, 1, 1)), Region(1, (0, 0, 0.5, 1)), Region(1, (0.5, 0, 1, 1))]
    words = [("部门", 0.01, 0.1, 0.25, 0.2), ("人员", 0.7, 0.1, 0.8, 0.2), ("甲", 0.6, 0.6, 0.7, 0.7)]
    assert cells(grid, words) == [["部门", "人员"], ["", "甲"]]
    assert not cells(grid[:2], words)


def test_missing_layout_word_keeps_source() -> None:
    """源文字不一致时不接受整页重排，缺字不能静默通过。"""
    from PIL import Image

    from app.services.knowledge_deepdoc import Region, arrange
    from app.services.knowledge_layout import PageLayout

    layout = PageLayout(100, 100, [[("右", 60, 10, 90, 40)], [("左", 1, 50, 20, 70)]])
    regions = [Region(1, (0, 0.5, 0.4, 0.9)), Region(1, (0.6, 0, 1, 0.7))]
    with Image.new("RGB", (100, 100)) as image:
        assert not arrange(image, regions, layout, "左中右")
        assert [b.text for b in arrange(image, regions, layout, "右左")] == ["左", "右"]


def test_candidate_is_cropped_and_recoverable(tmp_path: Path) -> None:
    """复核队列裁出可见区域，服务无结果时正文和已识别文字仍由原件提供。"""
    from PIL import Image

    from app.services.image_understanding import ImagePolicy, ImageRuntime
    from app.services.knowledge_deepdoc import Region
    from app.services.knowledge_layout import PageLayout
    from app.services.knowledge_parsing import _OcrCommands, _region_reviews, _reviewed_chunks
    from app.services.knowledge_review import ReviewQueue
    from app.services.model_discovery import MediaDraft

    runtime = ImageRuntime(
        policy=ImagePolicy(mode="smart"), vision=MediaDraft(kind="视觉", url="https://example.org/v1", model="test")
    )
    commands = _OcrCommands("render", "ocr", "eng", runtime, queue=ReviewQueue(tmp_path, runtime))
    commands.layout = PageLayout(500, 500, [[("流程图", 100, 60, 150, 90)], [("A", 150, 120, 160, 135)]])
    image = tmp_path / "page.png"
    Image.new("RGB", (500, 500)).save(image)
    slots = _region_reviews(commands, image, [Region(3, (0.2, 0.2, 0.8, 0.8))], 2, "原文", "A")
    assert len(slots) == 1 and slots[0].ticket.reason == "diagram"
    with Image.open(slots[0].ticket.path) as visible:
        assert visible.size == (300, 300)
    assert not list(_reviewed_chunks(slots[0]))
    assert slots[0].original == "原文\nA"
