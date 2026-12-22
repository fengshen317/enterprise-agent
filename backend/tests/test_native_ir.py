"""原生中间文档、切分边界与版面后处理回归。"""

import pytest

from app.services import knowledge_general as general
from app.services.knowledge_deepdoc import Region, cells, reading_order
from app.services.knowledge_ir import DocumentIR
from app.services.knowledge_parsing import parse_knowledge_document, render_document
from app.services.knowledge_strategy import ChunkOptions


def test_document_ir_replay(monkeypatch: pytest.MonkeyPatch) -> None:
    """同一份原段落可再次分块，无需原件，也不会继承旧检索线索。"""
    monkeypatch.setattr(general, "tokens", len)
    raw = "收料签字。\n1. 核实入库人。\n2. 核实领料人。\n\n后续事项。"
    ir = DocumentIR()
    first = parse_knowledge_document("单据.txt", raw.encode(), document_ir=ir, capture_fulltext=True)
    assert len(first) == 1
    restored = DocumentIR.model_validate_json(ir.model_dump_json())
    options = ChunkOptions(boundary="step", token_target=64)
    chunks = render_document(restored, options=options)
    assert [c.text for c in chunks] == ["收料签字。", "1. 核实入库人。", "2. 核实领料人。\n后续事项。"]
    assert chunks[1].positions[0]["line_start"] == 2  # type: ignore[index]
    assert first == render_document(restored)
    assert all("_ir" not in str(c.positions) for c in chunks)


def test_soft_target_keeps_sentence(monkeypatch: pytest.MonkeyPatch) -> None:
    """下一句可以略超软目标，避免为了凑满预算切开一句话。"""
    monkeypatch.setattr(general, "tokens", len)
    raw = "甲" * 49 + "。\n\n" + "乙" * 22 + "。\n\n" + "丙" * 13
    chunks = parse_knowledge_document("单据.txt", raw.encode(), chunk_options=ChunkOptions(token_target=64),
                                      document_ir=DocumentIR())
    assert len(chunks) == 2
    assert "乙" in chunks[0].text and chunks[1].text == "丙" * 13


def test_three_columns_and_span() -> None:
    """通栏标题下三栏独立排序，合并单元格只保留一次原值。"""
    title = Region(0, (0, 0, 1, 0.1))
    cols = [Region(1, (x, y, x + 0.23, 0.9)) for x, y in [(0.02, 0.3), (0.36, 0.2), (0.7, 0.15)]]
    assert reading_order([*reversed(cols), title]) == [title, *cols]
    grid = [Region(2, (0, y, 1, y + 0.3)) for y in [0.0, 0.33, 0.66]]
    grid += [Region(1, (x, 0, x + 0.5, 1)) for x in [0.0, 0.5]]
    grid.append(Region(5, (0, 0.33, 1, 0.63)))
    words = [("编号", 0.1, 0.1, 0.2, 0.2), ("名称", 0.6, 0.1, 0.7, 0.2),
             ("共用内容", 0.4, 0.4, 0.6, 0.5), ("3", 0.1, 0.7, 0.2, 0.8)]
    assert cells(grid, words) == [["编号", "名称"], ["共用内容", ""], ["3", ""]]
