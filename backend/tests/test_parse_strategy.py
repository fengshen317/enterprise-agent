"""策略仅改变新批次，正文和检索补充相互隔离。"""

from app.schemas.knowledge import NativeParseSettings
from app.services.knowledge_parsing import ParsedKnowledgeChunk, apply_strategy, parse_knowledge_document
from app.services.knowledge_strategy import ChunkOptions
from app.services.knowledge_text import index_text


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
