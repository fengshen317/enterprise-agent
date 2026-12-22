"""跨页表格延续、逻辑行与物理定位回归。"""

import pytest
from PIL import Image, ImageDraw

from app.services import knowledge_deepdoc as deepdoc
from app.services.knowledge_figures import retrieval_positions
from app.services.knowledge_ir import DocumentBlock, DocumentIR
from app.services.knowledge_parsing import render_document
from app.services.knowledge_strategy import ChunkOptions
from app.services.knowledge_table_continuation import link_pdf_tables


def _table(page: int, top: float, bottom: float, rows: list[list[str]], headers: int = 1,
           columns: list[float] | None = None) -> DocumentBlock:
    """模拟通过真实 TSR 网格校验的有序页内表格元素。"""
    height = (bottom - top) / len(rows)
    return DocumentBlock(text="\n".join(" | ".join(row) for row in rows), table_rows=rows, positions=[{
        "kind": "pdf", "page": page, "table_source": "deepdoc", "layout_type": "image_table",
        "coordinate_system": "page_ratio", "boxes": [[0.1, top, 0.9, bottom]],
        "table_columns": columns or [0.2, 0.5, 0.8], "table_header_rows": headers,
        "table_row_boxes": [[0.1, top + i * height, 0.9, top + (i + 1) * height] for i in range(len(rows))],
    }])


def test_repeated_and_missing_header_across_three_pages() -> None:
    """连续页复用逻辑表和表头，但引用仍以实际物理页为准。"""
    header = ["序号", "内容", "备注"]
    document = DocumentIR(extension=".pdf", blocks=[
        _table(1, 0.65, 0.97, [header, ["1", "验收", "合格"]]),
        _table(2, 0.06, 0.97, [header, ["2", "检查", "完成"], ["3", "记录", "待审"]]),
        _table(3, 0.06, 0.25, [["4", "登记", "通过"], ["5", "归档", "完成"]], 0),
    ])
    link_pdf_tables(document)
    chunks = render_document(document)
    positions = [c.positions[0] for c in chunks]
    assert len(chunks) == 3
    assert [p["page"] for p in positions] == [1, 2, 3]  # type: ignore[index]
    assert len({p["logical_table_id"] for p in positions}) == 1  # type: ignore[index]
    assert [p["logical_row_start"] for p in positions] == [1, 2, 4]  # type: ignore[index]
    assert positions[2]["table_header_inherited"] is True  # type: ignore[index]
    assert "| 序号 | 内容 | 备注 |" in chunks[2].text
    assert chunks == render_document(DocumentIR.model_validate_json(document.model_dump_json()))


def test_complementary_row_and_separate_table() -> None:
    """跨页互补数据关联同一逻辑行，列不一致的表保持独立。"""
    head = ["编号", "事项", "结果"]
    first = _table(1, 0.72, 0.98, [head, ["A1", "质检", ""]])
    second = _table(2, 0.04, 0.24, [["", "", "通过"], ["A2", "归档", "完成"]], 0)
    unrelated = _table(3, 0.04, 0.40, [head, ["B", "发货", "完成"]], columns=[0.15, 0.4, 0.85])
    document = DocumentIR(extension=".pdf", blocks=[first, second, unrelated])
    link_pdf_tables(document)
    assert first.positions[0]["logical_table_id"] == second.positions[0]["logical_table_id"]
    assert second.positions[0]["table_row_continuation"] is True
    assert second.positions[0]["logical_row_offset"] == 0
    assert first.positions[0]["logical_table_id"] != unrelated.positions[0]["logical_table_id"]
    assert first.table_rows == [head, ["A1", "质检", ""]]
    chunks = render_document(document, options=ChunkOptions(image_sentences=1))
    continuation = chunks[1]
    assert "A1" not in continuation.text
    assert any("A1" in hint for hint in continuation.positions[0]["search_hints"])  # type: ignore[index]
    assert "table_previous_row" not in retrieval_positions(continuation.positions, evidence=True)[0]  # type: ignore[operator]


def test_ruled_grid_overrides_distorted_column_prediction(monkeypatch: pytest.MonkeyPatch) -> None:
    """模型列中心偏差时，只用完整真实网格和原文词框恢复列。"""
    image = Image.new("RGB", (600, 800), "white")
    draw = ImageDraw.Draw(image)
    for x in (50, 150, 430, 550):
        draw.line((x, 50, x, 350), fill="black", width=2)
    for y in (50, 150, 250, 350):
        draw.line((50, y, 550, y), fill="black", width=2)
    words = [(v, x / 600, y / 800, (x + 30) / 600, (y + 16) / 800)
             for y, row in [(70, ("ID", "Task", "Result")), (170, ("A", "Check", "PASS")),
                            (270, ("B", "Store", "PASS"))]
             for x, v in zip((60, 160, 440), row, strict=True)]
    monkeypatch.setattr(deepdoc, "detect", lambda *_args, **_kwargs: [])
    layout = deepdoc.table_layout(image, (49 / 600, 49 / 800, 552 / 600, 352 / 800), words)
    assert layout is not None
    assert layout.rows == [["ID", "Task", "Result"], ["A", "Check", "PASS"], ["B", "Store", "PASS"]]
    assert layout.columns == pytest.approx([100 / 600, 290 / 600, 490 / 600], abs=0.006)
    # 表外文字不得静默丢弃，不能以部分命中的规则网格覆盖整块正文。
    assert deepdoc.table_layout(image, (49 / 600, 49 / 800, 552 / 600, 352 / 800),
                                [*words, ("outside", 0.0, 0.0, 0.05, 0.05)]) is None


def test_repeated_multilevel_header() -> None:
    """多级表头按原列保留层级，重复表头不计入逻辑数据行。"""
    header = [["设备", "检验", "检验"], ["编号", "项目", "结果"]]
    doc = DocumentIR(extension=".pdf", blocks=[
        _table(1, 0.5, 0.95, [*header, ["R1", "尺寸", "合格"]], 2),
        _table(2, 0.05, 0.4, [*header, ["R2", "外观", "合格"]], 2),
    ])
    link_pdf_tables(doc)
    chunks = render_document(doc)
    assert len(chunks) == 2
    assert "| 设备 / 编号 | 检验 / 项目 | 检验 / 结果 |" in chunks[0].text
    assert chunks[1].positions[0]["logical_row_start"] == 2  # type: ignore[index]
