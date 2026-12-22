"""基于授权来源逐句校验引用，保留原有文本和来源编号。"""

import asyncio
import math
import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from sqlalchemy import select

from app.core.errors import ApplicationError
from app.models.knowledge import KnowledgeIndexRun
from app.schemas.knowledge import KnowledgeChunk
from app.services.knowledge_hybrid import query_features, term_coverage, term_matches
from app.services.knowledge_reranker import matched_excerpt

if TYPE_CHECKING:
    from app.services.knowledge import KnowledgeService

SOURCE_MARK = re.compile(r"\[(\d+)\](?!\()")
_CODE = re.compile(r"(```[\s\S]*?(?:```|$)|`[^`\r\n]*`)")
_SENTENCE_END = re.compile(r"[。！？；!?;]|\.(?=\s|$|\[\d+\])")
_TRAILING_MARKS = re.compile(r"(?:[ \t]*\[\d+\](?!\())+")
_LIST_PREFIX = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)、]\s*)?")
_SOURCE_LABEL = re.compile(r"^[\s【】（）()：:，,、。.!；;和及与]*(?:(?:来源|出处|参考|引用|依据)"
                           r"(?:编号)?(?:为)?[\s【】（）()：:，,、。.!；;和及与]*)*$")
_NUMBER = re.compile(r"(?<![a-z0-9.])v?\d+(?:\.\d+)*(?:%|‰)?(?![a-z0-9]|\.\d)", re.I)
_MAX_CLAIMS = 24
_MAX_VECTOR_SOURCES = 12
_EVIDENCE_WINDOW = 700
_MAX_WINDOWS_PER_SOURCE = 3
_VECTOR_TIMEOUT = 8
_STRONG_SEMANTIC = 0.80
_MIN_SEMANTIC_TERMS = 0.55
_SEMANTIC_MARGIN = 0.06
_WORKFLOW_ACTIONS = re.compile(r"驳回|退回|打回|转办|转交|加签|会签|撤回|废止|回收|借阅|续借|签收|分发")
_ACTION_ALIASES = {"退回": "驳回", "打回": "驳回", "转交": "转办"}
_WRAPPED_CHINESE = re.compile(r"(?<=[\u3400-\u9fff])\r?\n(?=[\u3400-\u9fff])")
_ACTION_FACT_WIDTH = 6


@dataclass(frozen=True, slots=True)
class CitationClaim:
    """原答案内的事实片段范围及模型声明的引用编号。"""

    start: int
    end: int
    text: str
    marks: tuple[int, ...]


def citation_text(answer: str) -> str:
    """屏蔽代码中的方括号，保留可使用的引用文本。"""
    return " ".join(piece for i, piece in enumerate(_CODE.split(answer)) if i % 2 == 0)


def replace_source_marks(answer: str, replacement: Callable[[re.Match[str]], str]) -> str:
    """仅替换普通 Markdown 正文中的引用，保持代码原貌。"""
    return "".join(piece if i % 2 else SOURCE_MARK.sub(replacement, piece)
                   for i, piece in enumerate(_CODE.split(answer)))


def _plain(text: str) -> str:
    """去除引用、列表前缀及轻量 Markdown 装饰，保留专业名称。"""
    text = _LIST_PREFIX.sub("", replace_source_marks(text, lambda _: ""), count=1)
    return text.strip(" \t*#|。！？；.!?;")


def split_claims(answer: str) -> list[CitationClaim]:
    """按句和列表行划分答案，保留代码围栏、版本号和末尾引用。"""
    claims: list[CitationClaim] = []
    fenced = False
    offset = 0
    for line in answer.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        if body.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and body.strip() and not body.lstrip().startswith("#"):
            start = 0
            while start < len(body):
                match = _SENTENCE_END.search(body, start)
                end = match.end() if match else len(body)
                trailing = _TRAILING_MARKS.match(body, end)
                if trailing:
                    end = trailing.end()
                raw = body[start:end]
                marks = tuple(int(value) for value in SOURCE_MARK.findall(citation_text(raw)) if len(value) <= 4)
                text = replace_source_marks(raw, lambda _: "").strip()
                plain = _plain(text)
                # 模型常将“来源 [1]”放在句号之后或下一行，仍属于上一条事实。
                if marks and _SOURCE_LABEL.fullmatch(plain) and claims:
                    previous = claims[-1]
                    claims[-1] = replace(previous, marks=tuple(dict.fromkeys((*previous.marks, *marks))))
                elif re.search(r"[^\W_]", plain) and not _SOURCE_LABEL.fullmatch(plain) and (
                    marks or not text.endswith(("：", ":"))
                ):
                    claims.append(CitationClaim(offset + start, offset + end, text, marks))
                start = end
        offset += len(line)
    return claims


def _normalized(text: str) -> str:
    """统一全半角及数字分组形式，保持事实内容。"""
    text = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", text)


def _compact(text: str) -> str:
    """合并排版空白，允许原文中因 OCR 或换行分隔的字词匹配。"""
    return re.sub(r"\s+", "", _normalized(_plain(text)))


def _numbers(text: str) -> set[str]:
    """数字和版本号必须能在引用内容中找到对应的字面值。"""
    return set(_NUMBER.findall(_normalized(text)))


def _trusted(source: KnowledgeChunk) -> bool:
    """自动补引只使用可核对的原文或转录。"""
    return not any(isinstance(pos, dict) and (pos.get("generated") or pos.get("ocr_warning") == "noise")
                   for pos in source.positions)


def _actions(text: str) -> set[str]:
    """归并文控中同义的流程操作名称。"""
    return {_ACTION_ALIASES.get(action, action) for action in _WORKFLOW_ACTIONS.findall(text)}


def _workflow_conflict(question: str, claim: str, texts: Sequence[str]) -> bool:
    """当不同流程操作的后果被混用且有明确竞争证据时，要求重新核对。

    多操作比较问题仍由模型依据原文回答。对于单操作问题，检查支持该结论的原文
    句子或表格行是否描述该操作，避免整段相似的其他操作配置被误认成直接依据。
    """
    requested = _actions(question)
    if len(requested) != 1:
        return False
    subject = next(iter(requested))
    # 原生 PDF 的物理换行可能恰好把操作和后果分到两行，按实际标点还原自然句。
    pieces = [piece for text in texts for piece in re.split(
        r"[。；！？\r\n]", _WRAPPED_CHINESE.sub("", text),
    ) if _actions(piece)]
    target = [piece for piece in pieces if subject in _actions(piece)]
    competing = [piece for piece in pieces if subject not in _actions(piece)]
    if not competing:
        return False
    stated = _actions(claim) - requested
    if stated and not any(stated & _actions(piece) for piece in target):
        # 引用中有其他操作，但没有明确把它与所问操作关联，不能据此推出后续节点。
        if any(stated & _actions(piece) for piece in competing):
            return True
    compact_claim = _compact(claim)
    compact_question = _compact(question)
    claimed_facts = {compact_claim[i:i + _ACTION_FACT_WIDTH]
                     for i in range(len(compact_claim) - _ACTION_FACT_WIDTH + 1)
                     if compact_claim[i:i + _ACTION_FACT_WIDTH] not in compact_question}
    # 如果结论中的连续事实原文只出现在其他操作的说明，不能以同段标题关联作为直接依据。
    target_text = "\n".join(_compact(piece) for piece in target)
    competing_text = "\n".join(_compact(piece) for piece in competing)
    if claimed_facts and any(fact in competing_text for fact in claimed_facts):
        if not any(fact in target_text for fact in claimed_facts):
            return True
    scores = term_coverage(claim, [*target, *competing])
    matched = max(scores[:len(target)], default=0.)
    other = max(scores[len(target):], default=0.)
    return other >= 0.55 and other - matched >= 0.30


def supported_answer_terms(answer: str, question: str, sources: Sequence[KnowledgeChunk]) -> int:
    """估计原文可确认的回答新增词项，用于保留复核前较完整的答案。"""
    wanted = set(query_features(question))
    supported = set()
    for claim in split_claims(answer):
        texts = [_compact(sources[mark - 1].content) for mark in claim.marks if 0 < mark <= len(sources)]
        for term in query_features(claim.text).keys() - wanted:
            if any(term in text for text in texts):
                supported.add(term)
    return len(supported)


def supported_question_coverage(answer: str, question: str, sources: Sequence[KnowledgeChunk]) -> float:
    """判断回答是否覆盖问题所问的事项，重复题意只有实际来源中也出现才计入。"""
    features = query_features(question)
    if not features:
        return 0.0
    _, matches = term_matches(question, [citation_text(answer), *(source.content for source in sources)])
    supported = matches[0] & set().union(*matches[1:])
    return sum(features[term] for term in supported) / sum(features.values())


def review_citations(
    answer: str, question: str, sources: Sequence[KnowledgeChunk],
    similarities: Sequence[Sequence[float | None]] | None = None,
) -> str | None:
    """检查单句来源，缺失时仅为有直接证据的事实补引。

    句向量是相关性线索。数字、出处和明显冲突仍须由原文核对。
    返回 None 交由回答模型复查，不自行改写错误的事实。
    """
    claims = split_claims(answer)
    if not claims or len(claims) > _MAX_CLAIMS:
        return None
    texts = [source.content for source in sources]
    normalized = [_compact(text) for text in texts]
    numeric = [_numbers(text) for text in texts]
    insertions = []
    for i, claim in enumerate(claims):
        plain = _plain(claim.text)
        values = _numbers(plain)
        lexical = term_coverage(plain, texts)
        exact = [bool(_compact(plain) and _compact(plain) in text) for text in normalized]
        semantics = similarities[i] if similarities is not None and i < len(similarities) else []
        if claim.marks:
            if any(mark < 1 or mark > len(sources) for mark in claim.marks):
                return None
            cited = {mark - 1 for mark in claim.marks}
            if not values.issubset(set().union(*(numeric[j] for j in cited))):
                return None
            if _workflow_conflict(question, plain, [texts[j] for j in cited]):
                return None
            best_cited = max(lexical[j] for j in cited)
            # 对比每个事实自己的来源，而非仅检查整篇回答的编号集合。
            if not any(exact[j] for j in cited):
                for j in range(len(sources)):
                    if j not in cited and values.issubset(numeric[j]) and (
                        (exact[j] and best_cited < 0.45)
                        or (lexical[j] >= 0.65 and lexical[j] - best_cited >= 0.40)
                    ):
                        return None
                # 语义模型只补充可解释的错引判断，不能单独证明事实成立。
                cited_vectors = [semantics[j] for j in cited if j < len(semantics) and semantics[j] is not None]
                if cited_vectors and len(cited_vectors) == len(cited):
                    best_vector = max(value for value in cited_vectors if value is not None)
                    if any(
                        j not in cited and values.issubset(numeric[j]) and score is not None
                        and score >= _STRONG_SEMANTIC and score - best_vector >= _SEMANTIC_MARGIN
                        and lexical[j] >= _MIN_SEMANTIC_TERMS and lexical[j] - best_cited >= 0.20
                        for j, score in enumerate(semantics)
                    ):
                        return None
            continue
        if _compact(plain) in _compact(question) and len(_compact(plain)) > 6:
            # 复述题意不是新的出处，不能为问题本身自动添加证据。
            continue
        eligible = [j for j, source in enumerate(sources) if _trusted(source) and values.issubset(numeric[j])]
        direct = [j for j in eligible if exact[j] and len(_compact(plain)) >= 4]
        if direct:
            selected = direct[0]
        else:
            # 只有实际词项及语义共同支持，且候选间有足够差距，才补写模型漏掉的引用。
            scored = [(0.65 * score + 0.35 * lexical[j], j) for j in eligible
                      if j < len(semantics) and (score := semantics[j]) is not None
                      and score >= _STRONG_SEMANTIC and lexical[j] >= _MIN_SEMANTIC_TERMS]
            scored.sort(reverse=True)
            if not scored or len(eligible) != sum(j < len(semantics) and semantics[j] is not None for j in eligible):
                return None
            if len(scored) > 1 and scored[0][0] - scored[1][0] < _SEMANTIC_MARGIN:
                return None
            selected = scored[0][1]
        if _workflow_conflict(question, plain, [texts[selected]]):
            return None
        insertions.append((claim.end, f"[{selected + 1}]"))
    for offset, mark in reversed(insertions):
        answer = answer[:offset] + mark + answer[offset:]
    return answer


def needs_semantic_review(answer: str, sources: Sequence[KnowledgeChunk]) -> bool:
    """只有非原文逐字匹配的陈述需要额外向量请求。"""
    texts = [_compact(source.content) for source in sources]
    return any(
        not claim.marks or not any(
            0 < mark <= len(texts) and _compact(claim.text) in texts[mark - 1] for mark in claim.marks
        )
        for claim in split_claims(answer)
    )


def _windows(source: KnowledgeChunk) -> list[str]:
    """优先检查实际命中子块、其前后原文，同时限制模型输入量。"""
    text = source.content
    if len(text) <= _EVIDENCE_WINDOW:
        return [text]
    candidates = [matched_excerpt(source, _EVIDENCE_WINDOW), text[:_EVIDENCE_WINDOW], text[-_EVIDENCE_WINDOW:]]
    return list(dict.fromkeys(candidates))[:_MAX_WINDOWS_PER_SOURCE]


def _cosine(left: Sequence[float], right: Sequence[float]) -> float:
    """同一模型空间内的余弦相似度。"""
    denominator = math.sqrt(sum(v * v for v in left) * sum(v * v for v in right))
    return sum(a * b for a, b in zip(left, right, strict=True)) / denominator if denominator else 0.0


async def citation_similarities(
    service: "KnowledgeService", answer: str, sources: Sequence[KnowledgeChunk],
) -> list[list[float | None]] | None:
    """按索引批次绑定的向量模型匹配缺少引用的逐句内容。

    每个模型只接收其已有授权索引来源及当前待匹配事实。
    服务不可用时保留确定性的原文核查，避免额外阻塞问答。
    """
    claims = split_claims(answer)
    if not claims or len(claims) > _MAX_CLAIMS or len(sources) > _MAX_VECTOR_SOURCES:
        return None
    normalized = [_compact(source.content) for source in sources]
    pending = [i for i, claim in enumerate(claims) if not claim.marks or not any(
        0 < mark <= len(normalized) and _compact(claim.text) in normalized[mark - 1] for mark in claim.marks
    )]
    native = getattr(service, "native", None)
    run_ids = {source.index_run_id for source in sources if source.index_run_id}
    if native is None or not run_ids or not pending:
        return None
    matrix: list[list[float | None]] = [[None] * len(sources) for _ in claims]
    try:
        async with asyncio.timeout(_VECTOR_TIMEOUT):
            async with service.factory() as session:
                runs = (await session.scalars(
                    select(KnowledgeIndexRun).where(KnowledgeIndexRun.id.in_(run_ids))
                )).all()
            by_id = {run.id: run for run in runs}
            groups: dict[tuple[str, str], list[int]] = {}
            for j, source in enumerate(sources):
                run = by_id.get(source.index_run_id) if source.index_run_id else None
                if (run and run.document_id == source.document_id and run.kb_id == source.kb_id
                        and run.embedding_model and run.embedding_revision and _trusted(source)):
                    groups.setdefault((run.embedding_model, run.embedding_revision), []).append(j)
            # 不把不同嵌入模型空间的相似度混为一个分数。
            if len(groups) != 1:
                return None
            for (model, revision), indices in groups.items():
                connection = await native.embedding_profiles.resolve(model, revision)
                inputs = [_plain(claims[i].text)[:_EVIDENCE_WINDOW] for i in pending]
                ranges = {}
                for j in indices:
                    windows = _windows(sources[j])
                    ranges[j] = range(len(inputs), len(inputs) + len(windows))
                    inputs.extend(windows)
                vectors = []
                batch = min(service.settings.knowledge_embedding_batch_size, 8)
                for offset in range(0, len(inputs), batch):
                    vectors.extend(await native.vectors.embed(connection, inputs[offset:offset + batch]))
                for index, i in enumerate(pending):
                    for j in indices:
                        matrix[i][j] = max(_cosine(vectors[index], vectors[k]) for k in ranges[j])
    except (ApplicationError, TimeoutError):
        return None
    return matrix
