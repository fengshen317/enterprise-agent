"""统一问答的受控资料路由无需真实模型或数据库即可验证。"""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.schemas.auth import ResourceScope
from app.schemas.chat import MessageView
from app.schemas.knowledge import KnowledgeChunk, KnowledgeSearchResult
from app.services.chat_runtime import ChatRuntime
from app.services.chat_store import ChatStore
from app.services.controlled_answer import ControlledAnswer


@pytest.mark.asyncio
async def test_selected_controlled_library_uses_dedicated_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """显式选择受控库时固定检索范围，不把普通模型选择交给回答服务。

    Args:
        monkeypatch: 替换外部问答调用。
    """
    scope = ResourceScope(uuid4(), uuid4())
    kb_id = uuid4()
    answer = ControlledAnswer(answer="检验批次应记录 [1]", sources=[], mode="generated")
    call = AsyncMock(return_value=answer)
    monkeypatch.setattr("app.services.chat_runtime.answer_controlled", call)
    runtime = object.__new__(ChatRuntime)
    runtime.knowledge_service = SimpleNamespace()
    runtime.settings = Settings(_env_file=None, environment="test", knowledge_enabled=True)
    runtime.store = SimpleNamespace(run_scope=AsyncMock(return_value=scope))
    runtime._record_controlled_answer = AsyncMock()  # type: ignore[method-assign]

    result = await runtime._controlled_reply(uuid4(), "如何检验？", {"mode": "selected"}, str(kb_id))

    assert result == "检验批次应记录 [1]"
    assert call.await_args.args[3] == [kb_id]
    runtime._record_controlled_answer.assert_awaited_once()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_default_assistant_routes_only_relevant_controlled_hits(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认助手只把资料问题的高分受控片段送入独立回答路径。

    Args:
        monkeypatch: 替换外部问答调用。
    """
    scope = ResourceScope(uuid4(), uuid4())
    kb_id, document_id = uuid4(), uuid4()
    low = KnowledgeChunk(content="无关资料", kb_id=kb_id, document_id=document_id,
                         document_name="无关.txt", similarity=0.4)
    high = KnowledgeChunk(content="批次应记录", kb_id=kb_id, document_id=document_id,
                          document_name="制度.txt", similarity=0.9)
    exact = KnowledgeChunk(content="检验报告", kb_id=kb_id, document_id=document_id,
                           document_name="报告.txt", similarity=None)
    partial = exact.model_copy(update={"positions": [{"partial_match": True}]})
    retrieve = AsyncMock(return_value=KnowledgeSearchResult(chunks=[low, high, exact, partial]))
    call = AsyncMock(return_value=ControlledAnswer(answer="[1] 批次应记录", sources=[high], mode="generated"))
    monkeypatch.setattr("app.services.chat_runtime.answer_controlled", call)
    runtime = object.__new__(ChatRuntime)
    runtime.knowledge_service = SimpleNamespace(retrieve=retrieve)
    runtime.settings = Settings(_env_file=None, environment="test", knowledge_enabled=True)
    runtime.store = SimpleNamespace(run_scope=AsyncMock(return_value=scope))
    runtime._record_controlled_answer = AsyncMock()  # type: ignore[method-assign]

    assert await runtime._controlled_reply(uuid4(), "这个报告的要求是什么？", {"mode": "all_readable"}, None)
    assert call.await_args.kwargs["sources"] == [high, exact]
    retrieve.assert_awaited_once()
    call.reset_mock()
    retrieve.reset_mock()
    assert await runtime._controlled_reply(uuid4(), "你好", {"mode": "all_readable"}, None) is None
    retrieve.assert_not_awaited()
    call.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("question", ["2022 年 工 业 信 息 安 全都讲了什么", "2022年工业信息安全都讲了什么？"])
async def test_overview_without_document_marker(question: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """省略报告二字时仍查受控库，年份相同的低分无关材料不可入选。"""
    from app.services.knowledge_native import query_terms

    scope = ResourceScope(uuid4(), uuid4())
    source = KnowledgeChunk(content="2022年工业信息安全态势报告", kb_id=uuid4(), document_id=uuid4(),
                            document_name="colourful_background_1.pdf", similarity=0.5)
    other = source.model_copy(update={"content": "2022年财务报表", "document_id": uuid4()})
    retrieve = AsyncMock(return_value=KnowledgeSearchResult(chunks=[other, source]))
    answer = AsyncMock(return_value=ControlledAnswer(answer="事件分析 [1]", sources=[], mode="generated"))
    monkeypatch.setattr("app.services.chat_runtime.answer_controlled", answer)
    runtime = object.__new__(ChatRuntime)
    runtime.knowledge_service = SimpleNamespace(retrieve=retrieve)
    runtime.settings = Settings(_env_file=None, environment="test", knowledge_enabled=True)
    runtime.store = SimpleNamespace(run_scope=AsyncMock(return_value=scope))
    runtime._record_controlled_answer = AsyncMock()  # type: ignore[method-assign]
    result = await runtime._controlled_reply(uuid4(), question, {"mode": "all_readable"}, None)
    assert result == "事件分析 [1]"
    assert retrieve.await_args.kwargs["controlled"]
    assert query_terms(retrieve.await_args.args[1].query) == ["2022年工业信息安全"]
    assert answer.await_args.kwargs["sources"] == [source]
    assert answer.await_args.args[2] == question
    retrieve.reset_mock()
    for text in ("刚才你都讲了什么", "你好", "2022 年都讲了什么"):
        assert await runtime._controlled_reply(uuid4(), text, {"mode": "all_readable"}, None) is None
    assert await runtime._controlled_reply(uuid4(), question, {"mode": "selected"}, None) is None
    retrieve.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("can_read", [True, False])
async def test_controlled_history_rechecks_current_document(can_read: bool) -> None:
    """受控历史只在当前文件及索引运行仍可读时保留回答正文。

    Args:
        can_read: 模拟当前发布版本与权限是否仍有效。
    """
    scope = ResourceScope(uuid4(), uuid4())
    run_id, document_id, index_run_id = uuid4(), uuid4(), uuid4()
    message = MessageView(
        id=uuid4(), conversation_id=uuid4(), run_id=run_id, sequence=2, role="assistant",
        content="受控文件原文", status="completed", created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
    )
    records = [(run_id, {"controlled_answer": True, "controlled_sources": [
        {"document_id": str(document_id), "index_run_id": str(index_run_id)},
    ]})]
    session = SimpleNamespace(execute=AsyncMock(side_effect=[
        SimpleNamespace(all=lambda: records),
        SimpleNamespace(tuples=lambda: [(document_id, index_run_id)] if can_read else []),
    ]))
    store = object.__new__(ChatStore)

    await store.redact_controlled(scope, [message], session=session)

    assert message.content == ("受控文件原文" if can_read else "此回答引用的受控文件已更新或当前无权查看。")


@pytest.mark.asyncio
async def test_answer_keeps_only_used_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    """文档名与明确的表格选中状态交给模型，历史证据只保留回答实际使用的编号。"""
    from app.services.controlled_answer import _generate_answer

    table = "标题\n| 岗位 | 回执 |\n|---|---|\n| 技术 | ☐是 |\n| 管理 | ☑是 |\n| 项目 | × |\n| 二组 | ☐甲 ☑乙 |"
    row = KnowledgeChunk(
        content=table, kb_id=uuid4(), document_id=uuid4(), document_name="岗位配置.docx",
        positions=[{"layout_type": "image_table"}],
    )
    other = row.model_copy(update={"document_name": "无关文件.docx", "content": "其他材料"})
    sources = [other, row, other.model_copy(update={"document_name": "制度.txt"})]
    model = SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content="技术未勾选[2]，参照[3][2]。")))
    monkeypatch.setattr("app.services.controlled_answer.create_llm", lambda *_a, **_kw: model)
    service = SimpleNamespace(
        settings=Settings(_env_file=None, environment="test", document_control_model_url="https://models.example/v1",
                          document_control_model="model"),
    )
    answer = await _generate_answer(service, "哪些岗位需要回执？", sources, None)
    prompt = model.ainvoke.await_args.args[0][1][1]
    assert "岗位配置.docx" in prompt and "技术 · 回执：未勾选" in prompt and "管理 · 回执：已勾选" in prompt
    assert "项目 · 回执" not in prompt and "二组 · 回执" not in prompt
    assert answer.answer == "技术未勾选[1]，参照[2][1]。" and answer.sources == sources[1:]
    assert answer.sources[0].content == table
    model.ainvoke.return_value = SimpleNamespace(content="资料不足。[1]")
    insufficient = await _generate_answer(service, "岗位补贴是多少？", sources, None)
    assert insufficient.mode == "no_evidence" and not insufficient.sources
    model.ainvoke.return_value = SimpleNamespace(content="未见说明[4]")
    invalid = await _generate_answer(service, "岗位补贴是多少？", sources, None)
    assert invalid.mode == "extractive" and invalid.sources == sources
    for empty in ("[1]", "☑[1]", "[2] [3]", "[1]。"):
        model.ainvoke.return_value = SimpleNamespace(content=empty)
        bare = await _generate_answer(service, "第一步选了什么？", sources, None)
        assert bare.mode == "extractive" and bare.sources == sources

    from app.services.controlled_answer import _cited_answer, _model_excerpt

    text = "相邻段落\n目标条文\n补充说明"
    focused = other.model_copy(update={"content": text, "positions": [{"matched_span": [5, 9]}]})
    assert "【命中段落】\n目标条文" in _model_excerpt(focused, 1)
    assert focused.content == text
    generated = focused.model_copy(update={"positions": [{"generated": True}]})
    assert "模型图表解读，需与原文或转录互证" in _model_excerpt(generated, 1)
    broad = other.model_copy(update={"content": "培训服务，完成后平台发送提醒。"})
    details = other.model_copy(update={"content": "内部通知：通过平台。\n邮件通知：发送至用户邮箱。"})
    assert _cited_answer("支持内部通知、邮件通知 [1]", "有哪些方式", [broad, details]) is None
    assert _cited_answer("支持内部通知、邮件通知 [2]", "有哪些方式", [broad, details])
    # 只有其他片段包含回答特有的连续原文时，需要让模型复查，禁止服务端猜测编号。
    for invalid_content in ("[1]", "审批需要复核", "技术人员需三级复核并签字 [1]"):
        model.ainvoke.reset_mock()
        model.ainvoke.side_effect = [
            SimpleNamespace(content=invalid_content), SimpleNamespace(content="技术人员需三级复核并签字 [2]"),
        ]
        guide = row.model_copy(update={"content": "流程规定，技术人员需三级复核并签字。"})
        fixed = await _generate_answer(service, "技术人员需要怎样签字？", [other, guide], None)
        assert model.ainvoke.await_count == 2
        assert fixed.answer == "技术人员需三级复核并签字 [1]" and fixed.sources == [guide]


@pytest.mark.asyncio
async def test_native_answer_review_can_complete_omitted_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    """原生问答对非逐字陈述复核一次，补齐有依据的并列事实。"""
    from app.services.controlled_answer import _generate_answer

    source = KnowledgeChunk(
        content="通过 Redis / Celery 实现异步任务。基于 FastAPI SSE 实现流式响应。",
        kb_id=uuid4(), document_id=uuid4(), document_name="技术方案.pdf", index_run_id=uuid4(),
    )
    model = SimpleNamespace(ainvoke=AsyncMock(side_effect=[
        SimpleNamespace(content="异步任务使用 Redis 和 Celery。[1]"),
        SimpleNamespace(content="通过 Redis / Celery 实现异步任务。[1] 基于 FastAPI SSE 实现流式响应。[1]"),
    ]))
    monkeypatch.setattr("app.services.controlled_answer.create_llm", lambda *_a, **_kw: model)
    monkeypatch.setattr("app.services.controlled_answer.citation_similarities", AsyncMock(return_value=None))
    service = SimpleNamespace(
        native=object(),
        settings=Settings(_env_file=None, environment="test", document_control_model_url="https://models.example/v1",
                          document_control_model="model"),
    )
    result = await _generate_answer(service, "异步任务和流式响应使用哪些技术？", [source], None)
    assert model.ainvoke.await_count == 2
    assert "FastAPI SSE" in result.answer and result.sources == [source]
