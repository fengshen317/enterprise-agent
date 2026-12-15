"""验证结构索引的来源和边界。"""

from pathlib import Path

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


def test_caption_group_and_noise() -> None:
    """父块余量不足时将图注和图片一起后移，保留 OCR 原始内容。"""
    base = {"kind": "docx", "section": "视图"}
    image = {**base, "paragraph_start": 3, "image": 1}
    chunks = [
        ParsedKnowledgeChunk("前" * 450, [base]),
        ParsedKnowledgeChunk("摘要清单视图：", [{**base, "paragraph_end": 2}]),
        ParsedKnowledgeChunk("图示" * 20, [{**image, "generated": True}]),
        ParsedKnowledgeChunk("[ER Ea Ea Ea\n" + "目录" * 24, [{**image, "ocr": True}]),
    ]
    indexed = structure_chunks(chunks, 512)
    positions = [pos for item in indexed for pos in item.positions if isinstance(pos, dict)]
    assert [pos["parent_id"] for pos in positions] == [1, 2, 2, 2]
    assert positions[-1]["image_context"] == "摘要清单视图："
    assert positions[-1]["ocr_warning"] == "noise"
    assert [item.text for item in indexed] == [item.text for item in chunks]
    assert "image_context" not in chunks[-1].positions[0]  # type: ignore[operator]


def test_long_step_prefers_sentence() -> None:
    """逗号离上限更近时仍优先完整句。"""
    from app.services.knowledge_parsing import _split_long_text

    text = "甲" * 157 + "。下一步，" + "乙" * 100
    assert next(_split_long_text(text, 180)).endswith("。")


def test_figure_reading(tmp_path: Path) -> None:
    """预览仅留在明细，表格步骤不产生推断的箭头。"""
    from app.services.image_understanding import Transcription
    from app.services.knowledge_figures import FigureStore, figure_notes, retrieval_positions

    image = tmp_path / "visible.png"
    Image.new("RGB", (120, 120)).save(image)
    store = FigureStore()
    store.capture("x", image)
    assert store.previews["x"].startswith("/9j/")
    assert retrieval_positions([{"page": 1, "figure_jpeg": store.previews["x"]}]) == [{"page": 1}]
    notes, info = figure_notes(Transcription(
        text="步骤名称*\n步骤类型\n打回点\n校对\n必须全部通过\n0\n☑是\n批准\n必须全部通过\n0\n□是",
        description="审批配置",
    ))
    assert info["figure_type"] == "steps"
    assert "1. 校对\n2. 批准" in notes and "→" not in notes

def test_flow_part_is_a_parent_boundary() -> None:
    """同一子图的标注和线条互相补足，不混入正文、兄弟图或下一幅图。"""
    scope = {"section": "流程管理", "page": 17, "figure_type": "flowchart"}
    chunks = [
        ParsedKnowledgeChunk("审批流程", [scope]),
        ParsedKnowledgeChunk("转办", [{**scope, "figure_id": "a", "figure_part": 1}]),
        ParsedKnowledgeChunk("甲 → 乙", [{**scope, "figure_id": "a", "figure_part": 1, "generated": True}]),
        ParsedKnowledgeChunk("干预", [{**scope, "figure_id": "a", "figure_part": 2}]),
        ParsedKnowledgeChunk("驳回", [{**scope, "figure_id": "b", "figure_part": 2}]),
        ParsedKnowledgeChunk("说明", [scope]),
    ]
    assert [c.positions[0]["parent_id"] for c in structure_chunks(chunks)] == [1, 2, 2, 3, 4, 5]  # type: ignore[index]
