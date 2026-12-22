"""逐句引用匹配与保守补引的回归验证。"""

from uuid import uuid4

from app.schemas.knowledge import KnowledgeChunk
from app.services.knowledge_citations import replace_source_marks, review_citations, split_claims


def _source(text: str, *, generated: bool = False) -> KnowledgeChunk:
    """创建带来源身份的测试原文。"""
    return KnowledgeChunk(
        content=text, document_name="制度.pdf", document_id=uuid4(), kb_id=uuid4(),
        positions=[{"generated": generated}],
    )


def test_each_claim_checks_its_own_citation() -> None:
    """两条互换引用不能因全文同时引用两份文件而通过。"""
    sources = [_source("文控中心负责文件废止。"), _source("质量部门负责来料检验。")]
    assert review_citations("文控中心负责文件废止[2]。质量部门负责来料检验[1]。", "各部门职责", sources) is None
    assert review_citations("文控中心负责文件废止[1]。质量部门负责来料检验[2]。", "各部门职责", sources)


def test_missing_citation_uses_direct_evidence() -> None:
    """正文中确有对应的原句时补引，同时保持列表排版和重复引用。"""
    sources = [_source("文件审批完成后正式发布。\n文控中心负责回收废止文件。")]
    answer = "## 发布规则\n- 文件审批完成后正式发布。\n- 文控中心负责回收废止文件[1]。"
    result = review_citations(answer, "发布和回收规则是什么？", sources)
    assert result == "## 发布规则\n- 文件审批完成后正式发布。[1]\n- 文控中心负责回收废止文件[1]。"


def test_generated_summary_and_unsupported_number_cannot_supply_citation() -> None:
    """语义相似度再高也不能为不一致的数字或模型推断自动添加引用。"""
    assert review_citations("保存期限为30个月[1]。", "保存期限？", [_source("保存期限为3个月。")]) is None
    assert review_citations("保存期限为30个月。", "保存期限？", [_source("保存期限为30个月。", generated=True)],
                            [[0.99]]) is None
    assert review_citations("保存期限为30个月。", "保存期限？", [_source("保存期限为3个月。")],
                            [[0.99]]) is None


def test_sentence_boundaries_keep_versions_and_code_intact() -> None:
    """版本号及围栏代码不能被错误切为事实语句。"""
    answer = "版本为 V1.0。[1]\n```python\nprint(1)\n```\n文件已发布[1]。"
    claims = split_claims(answer)
    assert len(claims) == 2
    assert claims[0].text == "版本为 V1.0。"
    assert claims[0].marks == (1,)
    assert "print" not in claims[1].text


def test_source_annotation_attaches_to_previous_claim() -> None:
    """独立来源标注、换行来源标注和复选框释义不应被当成漏引。"""
    sources = [_source("岗位审批规则：补充文档审批信息 | 打回点 | ☐ 是")]
    answer = "补充文档审批信息的打回点未勾选。\n【来源】[1]"
    assert review_citations(answer, "哪个步骤没有勾选？", sources) == answer
    claims = split_claims(answer)
    assert len(claims) == 1 and claims[0].marks == (1,)
    assert review_citations("来源 [1]", "问题", sources) is None


def test_code_reference_is_not_renumbered() -> None:
    """代码数组索引和 Markdown 链接保持原样。"""
    answer = "调用接口[2]。\n```python\nitems[9]\n```\n行内 `items[7]` [2]"
    assert replace_source_marks(answer, lambda _: "[1]") == (
        "调用接口[1]。\n```python\nitems[9]\n```\n行内 `items[7]` [1]"
    )


def test_semantic_match_needs_lexical_support_and_complete_candidates() -> None:
    """语义辅助处理同义表述，候选缺分或语义不足时交回模型复查。"""
    sources = [_source("文件审批完成后正式发布。"), _source("其他部门负责审核资料。")]
    answer = "文件审批完成后应正式发布。"
    assert review_citations(answer, "审批后怎么办？", sources, [[0.91, 0.28]]) == answer + "[1]"
    assert review_citations(answer, "审批后怎么办？", sources, [[0.91, None]]) is None
    assert review_citations(answer, "审批后怎么办？", sources, [[0.72, 0.28]]) is None


def test_workflow_result_cannot_be_inferred_from_another_action() -> None:
    """同章中的其他操作结果不能直接作为所问操作的流程结论。"""
    sources = [_source("驳回的节点通过后，返回我；认为应由他人审批时可转办；加签通过后回到原节点继续流转。")]
    assert review_citations(
        "转办后会回到原节点，因为加签通过后回到原节点继续流转[1]。", "转办通过后到哪个节点？", sources,
    ) is None
    assert review_citations("加签通过后回到原节点继续流转。", "转办通过后到哪个节点？", sources) is None
    wrapped = [_source("需要补充意见时可加签，加签通过后\n回到原节点继续流转；认为应由他人审批时可转办。")]
    assert review_citations(
        "转办通过后回到原节点继续流转[1]。", "转办通过后到哪个节点？", wrapped,
    ) is None
    correct = [_source("转办同意后进入审批 B；加签通过后回到原节点继续流转。")]
    assert review_citations("转办同意后进入审批 B[1]。", "转办通过后到哪个节点？", correct)
