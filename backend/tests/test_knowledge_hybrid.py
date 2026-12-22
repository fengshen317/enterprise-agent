"""混合排序与匹配词边界回归。"""

from app.services.knowledge_hybrid import hybrid_scores, term_coverage


def test_term_coverage_prefers_distinctive_matching_terms() -> None:
    """中文技术词和英文完整词共同判断，不把短串误当作英文词。"""
    scores = term_coverage("审批流程 BAAI 模型", ["审批流程 BAAI", "审批 BA", "审批流程 BAAI2"])
    assert scores[0] > scores[2] > scores[1]


def test_hybrid_uses_lexical_and_preserves_semantic() -> None:
    """语义分差很小时，真实词项覆盖可把证据提到前面。"""
    scores = hybrid_scores("验收记录", ["验收记录", "其他事项"], [0.64, 0.68], [0.01, 0.03], [1., 1.])
    assert scores[0].combined > scores[1].combined
    assert scores[0].lexical == 1.0
