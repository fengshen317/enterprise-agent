"""基于已授权候选选择互补原文，并为回答提供可追溯的重点摘录。"""

import re
from collections.abc import Sequence

from app.schemas.knowledge import KnowledgeChunk
from app.services.knowledge_hybrid import term_matches

_NEW_COVERAGE_MIN = 0.08
_SCORE_MARGIN = 0.18
_MAX_EXCERPT = 360
_MAX_EXCERPTS = 3


def _rank_score(chunk: KnowledgeChunk) -> float | None:
    """优先使用已有融合重排得分，避免引入不相容的分数。"""
    position = chunk.positions[0] if chunk.positions else None
    if not isinstance(position, dict):
        return None
    for name in ("ranking_score", "hybrid_score"):
        value = position.get(name)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    return None


def select_complementary(query: str, candidates: Sequence[KnowledgeChunk], top_k: int) -> list[KnowledgeChunk]:
    """保留首条排序结果，让后续相近候选优先补齐还未覆盖的查询词项。

    原文、来源、坐标和向量分数保持原状；只在有足够新增覆盖且相关得分接近时换位。
    """
    if len(candidates) <= top_k or top_k <= 1:
        return list(candidates[:top_k])
    pool = list(candidates[:max(12, top_k * 3)])
    weights, matched = term_matches(query, [item.content for item in pool])
    selected = [0]
    covered = set(matched[0])
    for _ in range(1, top_k):
        remaining = [i for i in range(len(pool)) if i not in selected]
        first = remaining[0]
        base = _rank_score(pool[first])
        base_gain = sum(weights[term] for term in matched[first] - covered)
        choice, best_gain = first, base_gain
        if base is not None:
            for i in remaining[1:]:
                score = _rank_score(pool[i])
                if pool[i].kb_id != pool[first].kb_id or score is None or score < base - _SCORE_MARGIN:
                    continue
                gain = sum(weights[term] for term in matched[i] - covered)
                if gain >= base_gain + _NEW_COVERAGE_MIN and gain > best_gain:
                    choice, best_gain = i, gain
        selected.append(choice)
        covered.update(matched[choice])
    return [pool[i] for i in selected]


def focused_passages(question: str, content: str) -> list[str]:
    """按互补查询词选取原文自然句，避免读取长父块时遗漏后半段要点。"""
    if len(content) <= _MAX_EXCERPT:
        return []
    # PDF 硬换行保留原样，先按自然句和 Markdown 行选择，再给极长单元限定长度。
    pieces = [part.strip() for part in re.split(
        r"(?<=[。！？；])|\n\s*\n|\n(?=\s*(?:[-*•]|\d+[.)、]|\||标注：|说明：|节点：))",
        content,
    ) if len(part.strip()) >= 8]
    pieces = [part[i:i + _MAX_EXCERPT] for part in pieces for i in range(0, len(part), _MAX_EXCERPT)]
    weights, matches = term_matches(question, pieces)
    covered: set[str] = set()
    selected = []
    for _ in range(min(_MAX_EXCERPTS, len(pieces))):
        index, gain = max(((i, sum(weights[t] for t in matched - covered)) for i, matched in enumerate(matches)
                           if i not in selected), key=lambda item: item[1], default=(0, 0.0))
        if gain < _NEW_COVERAGE_MIN:
            break
        selected.append(index)
        covered.update(matches[index])
    return [pieces[index] for index in sorted(selected)]
