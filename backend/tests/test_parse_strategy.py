"""策略仅改变新批次，正文和检索补充相互隔离。"""

from pathlib import Path

import pytest

from app.schemas.knowledge import NativeParseSettings
from app.services.knowledge_parsing import ParsedKnowledgeChunk, apply_strategy, parse_knowledge_document
from app.services.knowledge_strategy import ChunkOptions
from app.services.knowledge_text import index_text


def test_visual_isolation() -> None:
    """图表独立模式下，表格和相邻正文不能共用父块。"""
    from app.services.knowledge_parsing import structure_chunks

    rows = [
        ParsedKnowledgeChunk(text, [{"section": "接收", **extra}])
        for text, extra in [("来料登记", {}), ("批号", {"table": 1}), ("复核", {})]
    ]
    isolated = structure_chunks(rows, separate_figures=True)
    assert [row.positions[0]["parent_id"] for row in isolated] == [1, 2, 3]
    assert len({row.positions[0]["parent_id"] for row in structure_chunks(rows)}) == 1


def test_budget_overlap_preserves_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    """跨块线索不改变原文与段落定位。"""
    from app.services import knowledge_general

    monkeypatch.setattr(knowledge_general, "tokens", len)
    body = "甲" * 40 + "收货批次。" + "\n\n" + "乙" * 42
    rows = parse_knowledge_document("a.txt", body.encode(), chunk_options=ChunkOptions(
        token_target=64, overlap_percent=10,
    ))
    assert rows[1].text == "乙" * 42
    assert rows[1].positions[0]["token_count"] == 42
    assert rows[1].positions[0]["line_start"] == 3
    assert "收货批次。" in index_text(rows[1].text, rows[1].positions)


def test_ocr_disabled_does_not_run_recognizer(tmp_path: Path) -> None:
    """保留版面与增强能力的同时关闭本地图片识别。"""
    from app.services.knowledge_parsing import _OcrCommands, _recognize_image

    commands = _OcrCommands("render", "invalid", "eng", image_ocr=False, deepdoc=True)
    assert _recognize_image(commands, tmp_path / "page.png", "test", 0) == ""


def test_context_respects_sections() -> None:
    """图前后各取完整句，表格不得借用下一章节。"""
    rows = [
        ParsedKnowledgeChunk(text, [{"section": "审批", **extra}])
        for text, extra in [
            ("首句。需会签。", {}), ("示意图", {"image": 1}), ("退回修改。次句。", {}),
            ("表头", {"table": 1}), ("另一节", {"section": "变更"}),
        ]
    ]
    apply_strategy(rows, ChunkOptions(image_sentences=1, table_sentences=1, questions=True))
    assert rows[1].text == "示意图"
    assert "需会签。\n退回修改。" in index_text(rows[1].text, rows[1].positions)
    assert "另一节" not in index_text(rows[3].text, rows[3].positions)
    assert "次句。" in index_text(rows[3].text, rows[3].positions)


def test_paragraph_strategy_is_scoped() -> None:
    """选择逐段后不影响下一次使用旧设置的解析。"""
    body = "第一段。\n\n第二段。".encode()
    settings = NativeParseSettings(max_chunk_characters=512, long_span_overlap_characters=0,
                                   chunk_options=ChunkOptions(boundary="paragraph"))
    chunks = parse_knowledge_document("demo.txt", body, chunk_options=settings.chunk_options)
    assert [c.text for c in chunks] == ["第一段。", "第二段。"]
    assert len(parse_knowledge_document("demo.txt", body)) == 1




def test_step_without_blank_line() -> None:
    """紧邻的编号步骤不因缺少空行而合并，说明行留在对应步骤内。"""
    body = "步骤一 提交申请。\n填写说明。\n步骤二 主管审核。"
    chunks = parse_knowledge_document("demo.txt", body.encode(), chunk_options=ChunkOptions(boundary="step"))
    assert [c.text for c in chunks] == ["步骤一 提交申请。\n填写说明。", "步骤二 主管审核。"]
