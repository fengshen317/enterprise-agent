"""验证结构索引的来源和边界。"""

from PIL import Image

from app.services.knowledge_panels import panel_count, read_panel
from app.services.knowledge_parsing import ParsedKnowledgeChunk, structure_chunks


def test_parent_boundaries() -> None:
    """同章图表跟随正文，逻辑页、章节与长段不能串组。"""
    chunks = [
        ParsedKnowledgeChunk("正文", [{"section": "规范 / 操作"}]),
        ParsedKnowledgeChunk("图片", [{"section": "规范 / 操作", "image": 1}]),
        ParsedKnowledgeChunk("表格", [{"section": "规范 / 检验", "table": 1}]),
        ParsedKnowledgeChunk("长" * 1500, [{"section": "规范 / 检验"}]),
    ]
    indexed = structure_chunks(chunks)
    assert [item.positions[0]["parent_id"] for item in indexed] == [1, 1, 2, 3]  # type: ignore[index]
    assert chunks[0].positions == [{"section": "规范 / 操作"}]
    assert [item.text for item in chunks] == [item.text for item in indexed]


def test_stacked_slides() -> None:
    """仅凭高宽比不能切页。"""
    image = Image.new("RGB", (800, 1350), "white")
    assert panel_count(image) == 1
    image.paste("blue", (0, 430, 800, 450))
    image.paste("blue", (0, 880, 800, 900))
    assert panel_count(image) == 3


def test_parent_limit_and_summary() -> None:
    """不同父块需保留独立摘要与定位。"""
    from app.services.knowledge_native import outline

    source = [ParsedKnowledgeChunk(label * 160, [{"page": 1}]) for label in ("正文", "其他")]
    children = structure_chunks(source, 512)
    assert len(outline(children)) == 2
    assert len(outline(structure_chunks(source))) == 1


def test_sparse_layout_fallback() -> None:
    """没有可用版面时，保留常规 OCR 的完整结果。"""
    image = Image.new("RGB", (800, 450), "white")
    assert read_panel(image, lambda _, mode: "" if mode == "tsv" else "标题\n正文") == ["标题", "正文"]
