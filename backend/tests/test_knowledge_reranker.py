"""验证知识库候选重排的输入上限与模型返回契约。"""

from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.core.config import Settings
from app.core.errors import ApplicationError
from app.schemas.knowledge import KnowledgeChunk
from app.services import knowledge_reranker


class _FakeModel:
    """为排序测试返回固定的模型结果。"""

    def __init__(self, content: str) -> None:
        """保存要返回的内容。"""
        self.content = content

    async def ainvoke(self, messages: list[tuple[str, str]]) -> SimpleNamespace:
        """返回固定文本，不执行真实模型请求。"""
        _ = messages
        return SimpleNamespace(content=self.content)


def _settings() -> Settings:
    """创建只提供重排测试所需 Token 限额的最小配置。"""
    return Settings.model_construct(model_max_tokens=1000)


def _chunk(content: str) -> KnowledgeChunk:
    """创建具有独立来源 ID 的检索候选。"""
    return KnowledgeChunk(
        content=content, kb_id=uuid4(), document_id=uuid4(), document_name="测试文档",
    )


@pytest.mark.asyncio
async def test_rerank_applies_valid_order_and_keeps_candidates_past_model_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """按模型顺序重排前 24 项，未送入模型的候选继续保留。"""
    chunks = [_chunk(f"片段 {index}") for index in range(26)]
    order = list(reversed(range(24)))
    monkeypatch.setattr(knowledge_reranker, "create_llm", lambda *_args, **_kwargs: _FakeModel(str(order)))
    result = await knowledge_reranker.rerank_chunks(_settings(), "问题", chunks)

    assert result[:24] == [chunks[index] for index in order]
    assert result[24:] == chunks[24:]


@pytest.mark.asyncio
async def test_rerank_rejects_duplicate_or_missing_indexes(monkeypatch: pytest.MonkeyPatch) -> None:
    """模型漏项或重复项时显式失败，不能伪装成重排成功。"""
    chunks = [_chunk("片段一"), _chunk("片段二")]
    monkeypatch.setattr(knowledge_reranker, "create_llm", lambda *_args, **_kwargs: _FakeModel("[0, 0]"))

    with pytest.raises(ApplicationError, match="完整返回候选顺序"):
        await knowledge_reranker.rerank_chunks(_settings(), "问题", chunks)


@pytest.mark.asyncio
async def test_rerank_skips_model_for_single_candidate(monkeypatch: pytest.MonkeyPatch) -> None:
    """单个候选无需消耗重排模型调用。"""
    monkeypatch.setattr(knowledge_reranker, "create_llm", lambda *_args, **_kwargs: pytest.fail("不应调用模型"))
    chunks = [_chunk("唯一片段")]

    assert await knowledge_reranker.rerank_chunks(_settings(), "问题", chunks) == chunks


@pytest.mark.asyncio
async def test_cross_encoder_scores_and_matched_span(monkeypatch: pytest.MonkeyPatch) -> None:
    """专用接口返回乱序分数时按索引还原，长父块中的命中段落仍参与重排。"""
    import json

    from pydantic import SecretStr

    settings = Settings.model_construct(llm_provider="openai_compatible", llm_model="BAAI/bge-reranker-v2-m3",
                                        llm_base_url="https://example.test/v1", llm_api_key=SecretStr("test"))
    first = _chunk("前文" * 1300 + "检验记录")
    first.positions = [{"matched_span": [2600, 2604]}]
    second = _chunk("不相关")
    actual_client = httpx.AsyncClient

    async def respond(request: httpx.Request) -> httpx.Response:
        """核对请求路径、传入证据和分数顺序。"""
        assert request.url.path == "/v1/rerank"
        payload = json.loads(request.content)
        assert "检验记录" in payload["documents"][1]
        assert payload["top_n"] == 2
        return httpx.Response(200, json={"results": [{"index": 1, "relevance_score": 0.95},
                                                      {"index": 0, "relevance_score": 0.1}]})

    monkeypatch.setattr(knowledge_reranker.httpx, "AsyncClient",
                        lambda **kwargs: actual_client(transport=httpx.MockTransport(respond), **kwargs))
    result = await knowledge_reranker.rerank_chunks(settings, "检验记录", [second, first])
    assert result[0].content == first.content and result[0].positions[0]["rerank_score"] == 0.95
    assert result[0].positions[0]["matched_span"] == [2600, 2604]


@pytest.mark.asyncio
async def test_cross_encoder_preserves_evidence_quality(monkeypatch: pytest.MonkeyPatch) -> None:
    """模型对解读和原文评分接近时优先有原文依据的候选。"""
    settings = Settings.model_construct(llm_provider="openai_compatible", llm_model="BAAI/bge-reranker-v2-m3")
    description = _chunk("审批规则")
    description.positions = [{"generated": True, "hybrid_score": 0.5}]
    original = _chunk("审批规则")
    original.positions = [{"hybrid_score": 0.5}]

    async def scores(*_args: object) -> list[float]:
        """模拟解读的评分略高于原文。"""
        return [0.91, 0.88]

    monkeypatch.setattr(knowledge_reranker, "cross_encoder_scores", scores)
    result = await knowledge_reranker.rerank_chunks(settings, "审批规则", [description, original])
    assert result[0].document_id == original.document_id
    assert result[1].positions[0]["rerank_score"] == 0.91
