"""授权候选上的词项覆盖与向量融合，参考 RAGFlow 的混合相似度。"""

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

_CJK = re.compile(r"[\u3400-\u9fff]+")
_LATIN = re.compile(r"[a-z0-9]+(?:[-_./][a-z0-9]+)*", re.ASCII)
_QUESTION_GLUE = re.compile(
    r"请问|帮我|什么|哪些|哪种|怎么|如何|是否|能否|多少|为什么|有没有|"
    r"可以|使用了|需要哪些|有哪些|怎么样|的|了|吗|呢|是"
)
_MAX_TERMS = 128


def _normal(text: str) -> str:
    """统一全半角与大小写，保留真实词项边界。"""
    return unicodedata.normalize("NFKC", text).casefold()


def query_features(query: str) -> dict[str, float]:
    """中文连续二三元组和英文技术词共同参与覆盖评分。"""
    text = _QUESTION_GLUE.sub(" ", _normal(query))
    terms: dict[str, float] = {}
    for part in _CJK.findall(text):
        for width, weight in ((2, 1.0), (3, 1.4)):
            for i in range(len(part) - width + 1):
                terms[part[i:i + width]] = weight
    for word in _LATIN.findall(text):
        if len(word) >= 2:
            terms[word] = 2.0
    return dict(list(terms.items())[:_MAX_TERMS])


def term_matches(query: str, texts: Sequence[str]) -> tuple[dict[str, float], list[set[str]]]:
    """计算同一候选集合中的一致词项权重及匹配集合。"""
    features = query_features(query)
    if not features:
        return {}, [set() for _ in texts]
    found: list[set[str]] = []
    frequency: Counter[str] = Counter()
    for text in texts:
        normalized = _normal(text)
        # 只合并汉字间的 OCR 空白，英文词与编号仍要求完整边界。
        compact = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", normalized)
        latin = set(_LATIN.findall(normalized))
        matches = {term for term in features if (term in compact if _CJK.fullmatch(term) else term in latin)}
        found.append(matches)
        frequency.update(matches)
    weights = {term: weight * (1 + math.log((len(texts) + 1) / (frequency[term] + 1)))
               for term, weight in features.items()}
    denominator = sum(weights.values())
    return {term: value / denominator for term, value in weights.items()}, found


def term_coverage(query: str, texts: Sequence[str]) -> list[float]:
    """在有权候选集合内估计词项区分度，按查询词权重归一化。"""
    weights, found = term_matches(query, texts)
    return [sum(weights[term] for term in matches) for matches in found]


@dataclass(frozen=True)
class HybridScore:
    """可解释的混合评分，原始余弦值仍独立保留。"""

    lexical: float
    combined: float


def hybrid_scores(query: str, texts: Sequence[str], similarities: Sequence[float | None],
                  recall_weights: Sequence[float], evidence_weights: Sequence[float]) -> list[HybridScore]:
    """以语义和查询词覆盖主排序，RRF 仅作为小幅召回先验。"""
    coverage = term_coverage(query, texts)
    peak = max(recall_weights, default=0.) or 1.
    result = []
    for lexical, similarity, prior, evidence in zip(
        coverage, similarities, recall_weights, evidence_weights, strict=True,
    ):
        vector = min(1., max(0., similarity or 0.))
        combined = (0.60 * vector + 0.35 * lexical + 0.05 * prior / peak) * min(1.15, evidence)
        result.append(HybridScore(lexical, combined))
    return result
