"""验证知识库候选重排的输入上限与模型返回契约。"""

from types import SimpleNamespace
from uuid import uuid4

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
