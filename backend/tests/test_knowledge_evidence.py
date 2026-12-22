"""验证互补召回及重点证据摘录仍使用可核对的原文。"""

from uuid import uuid4

from app.schemas.knowledge import KnowledgeChunk
from app.services.knowledge_evidence import focused_passages, select_complementary


def test_complementary_candidate_fills_missing_question_terms() -> None:
    """近似排名中优先补齐不同要点，保留文档来源和首条。"""
    kb_id, document_id = uuid4(), uuid4()
    candidates = [KnowledgeChunk(
        content=text, kb_id=kb_id, document_id=document_id, document_name="技术方案.pdf",
        positions=[{"ranking_score": score}],
    ) for text, score in [
        ("异步任务使用 Redis Celery。", 0.90),
        ("异步任务使用 Redis。", 0.84),
        ("流式响应使用 FastAPI SSE。", 0.80),
        ("数据归档使用其他系统。", 0.79),
    ]]
    result = select_complementary("异步任务和流式响应如何实现？", candidates, 2)
    assert result == [candidates[0], candidates[2]]
    assert result[1].positions == candidates[2].positions


def test_complementary_never_displaces_a_much_stronger_result() -> None:
    """避免为了覆盖词项把低相关证据加入正式引用。"""
    kb_id = uuid4()
    candidates = [KnowledgeChunk(
        content=text, kb_id=kb_id, document_id=uuid4(), document_name="技术方案.pdf",
        positions=[{"ranking_score": score}],
    ) for text, score in [
        ("异步任务使用 Redis。", 0.95),
        ("异步任务使用 Celery。", 0.9),
        ("流式响应使用 SSE。", 0.1),
    ]]
    assert select_complementary("异步任务和流式响应如何实现？", candidates, 2) == candidates[:2]


def test_focus_retains_multiple_direct_passages_in_source_order() -> None:
    """父块较长时保留两个问题要点对应的原句，不改写内容。"""
    first = "异步任务通过 Redis 和 Celery 实现。"
    second = "流式响应基于 FastAPI SSE。"
    content = first + "\n" + "项目无关说明。" * 80 + "\n" + second
    assert focused_passages("异步任务和流式响应如何实现？", content) == [first, second]
