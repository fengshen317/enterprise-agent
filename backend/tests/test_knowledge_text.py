"""原始转录、阅读正文和检索语境不能互相覆盖。"""

from app.services.knowledge_figures import retrieval_positions
from app.services.knowledge_text import index_positions, index_text, reading_text


def test_icon_evidence() -> None:
    """只有整字段匹配的图标能去除，版本、状态、简称和同前缀业务词保留。"""
    pos = [{"ocr": True, "layout_type": "image_panel", "screen_icons": [
        ["国查看流程图", "国"], ["Gy 查看流程状态", "Gy"], ["口", "口"], ["版本号", "伪造"],
    ]}]
    raw = "国查看流程图\tGy 查看流程状态\n口\t版本号\tV1.0\n国家标准\t产品质量部"
    cleaned = "查看流程图\t查看流程状态\n版本号\tV1.0\n国家标准\t产品质量部"
    assert reading_text(raw, pos) == cleaned
    assert index_text(raw, pos) == cleaned
    stored = index_positions(pos, raw, cleaned)
    assert stored != pos and "index_text" not in pos[0]
    assert retrieval_positions(stored) == pos
    assert "screen_icons" not in str(retrieval_positions(stored, evidence=True))


def test_context_without_noise() -> None:
    """丢掉无意义碎片，不丢工业编号、接口名、数值、中文或原件证据。"""
    pos = [{"ocr": True, "ocr_warning": "noise", "section": "技术架构", "image_context": "云存储对接"}]
    raw = "�\nEe Eis EE\n###\nA-1.2\nQMS\nSSO\nAPI\n12.5 kW\n10%\n1000\n上传      文件\n通过\n通过"
    clean = "A-1.2\nQMS\nSSO\nAPI\n12.5 kW\n10%\n1000\n上传\t文件\n通过\n通过"
    assert reading_text(raw, pos) == clean
    value = index_text(raw, pos)
    assert value == "技术架构\n云存储对接\n" + clean
    assert index_text(raw, index_positions(pos, raw, value)) == value
    assert "�" in raw and "云存储" not in reading_text(raw, pos)


def test_preserve_sensitive_layouts() -> None:
    """正文、复选框、重复流程节点、架构名、空表格列禁止被清洗器改写。"""
    raw = "A A A\nSSO      OAuth\n☑\t☐\n--\n| 批准 |  | 1 |\n| 批准 |  | 1 |"
    for patch in [{"ocr": False}, {"layout_type": "image_table"}, {"figure_type": "architecture"},
                  {"figure_part": 1}, {"generated": True}, {"ocr_source": "vision"}]:
        positions = [{"ocr": True, "ocr_warning": "noise", **patch}]
        assert reading_text(raw, positions) == raw
        assert index_text(raw, positions) == raw
    assert index_text(raw, []) == raw
    assert index_positions([], raw, raw) == []


def test_chinese_anchors_are_bounded_and_keep_identifiers() -> None:
    """长问句拆为相邻汉字，多处命中才补召回，交界标点和英文编号不拼接。"""
    from app.services.knowledge_native import identifier_terms, index_terms
    from app.services.knowledge_text import chinese_anchors

    value = "采购审批，变更记录 LOT-7302"
    assert set(chinese_anchors(value)) == {"采购", "购审", "审批", "变更", "更记", "记录"}
    assert len(chinese_anchors("".join(chr(i) for i in range(20000, 22000)))) <= 24
    assert chinese_anchors("LOT-7302") == []
    assert index_terms(value)[:len(identifier_terms(value))] == identifier_terms(value)
    assert "审批" in index_terms(value)
    assert index_terms("LOT-7302") == identifier_terms("LOT-7302")


def test_visual_heading_and_fields_are_locally_anchored() -> None:
    """仅当首屏标题后的本地行与视觉首行吻合时补标题，字段复原只改空白。"""
    from app.services.knowledge_text import screen_evidence

    local = "企业总部\n质量体系文件\n所属部门\t品控部\n版本号\tV2.0"
    vl = "质量体系文件\n所属部门 品控部\n版本号 V2.0"
    assert not screen_evidence(local, "审批附件\n提交申请").get("local_heading")
    assert not screen_evidence(local, "企业总部\n质量体系文件").get("local_heading")
    extra = screen_evidence(local, vl)
    assert extra["local_heading"] == "企业总部"
    pos = [{"layout_type": "image_panel", "ocr_source": "vision", "ocr": True, **extra}]
    assert reading_text(vl, pos) == local
    assert index_text(vl, pos) == local
    assert "企业总部" not in vl
    assert "screen_fields" not in str(retrieval_positions(pos, evidence=True))


def test_citation_covers_matching_child() -> None:
    """长父块中位于末尾的证据也要出现在历史可打开的 500 字摘录内。"""
    from app.services.knowledge_text import citation_excerpt

    parent = "前置说明" * 240 + "\n目标段落是这个。\n" + "相关说明" * 70
    start = parent.index("目标")
    excerpt = citation_excerpt(parent, [{"matched_span": [start, start + 8]}])
    assert len(excerpt) == 500 and "目标段落是这个。" in excerpt and excerpt in parent
    for bad in ([-12, 8], [9999, 11111], None, ["1000", 1110]):
        assert citation_excerpt(parent, [{"matched_span": bad}]) == parent[:500]
    assert citation_excerpt(parent, []) == parent[:500]
    assert citation_excerpt("简短内容", []) == "简短内容"


def test_rank_evidence_by_explicit_layout_not_invented_content() -> None:
    """提问点名图表时优先原图行列，不能让描述、相邻噪声或无关表格喧宾夺主。"""
    from app.services.knowledge_text import evidence_weight

    table = [{"layout_type": "image_table"}]
    diagram = [{"figure_type": "architecture", "image": "img1"}]
    assert evidence_weight("架构图中的接口", diagram) > evidence_weight("架构图中的接口", table)
    assert evidence_weight("配置表里未勾选的选项", table) > evidence_weight("配置表里未勾选的选项", [])
    assert evidence_weight("运行如何表现", table) == evidence_weight("运行如何表现", [])
    assert evidence_weight("如何调度", [{"ocr_warning": "noise"}]) < evidence_weight("如何调度", [])
    assert evidence_weight("架构图的服务组件", [{"figure_type": "architecture", "generated": True}]) < 1
    assert evidence_weight("审批步骤", [{}]) == 1


def test_image_caption_must_fit_index_budget() -> None:
    """图注与标题不能挤掉正文，检索增强不能导致原本能向量化的满长正文越界。"""
    pos = [{"image": 2, "section": "档案管理", "image_context": "包含多个版本的归档情况"}]
    raw = "甲" * 248 + "末尾版本号"
    assert index_text(raw, pos, limit=256) == raw
    assert index_text(raw, pos, limit=len(raw) + 5) == "档案管理\n" + raw
    assert index_text(raw, pos, limit=len(raw) - 1) == raw
    assert index_text(raw, pos, limit=512).endswith("包含多个版本的归档情况\n" + raw)


def test_diagram_labels_and_list_retrieval() -> None:
    """图内多个标注不应拼成一个节点，点名枚举问题优先匹配确实列举了多项的片段。"""
    from app.services.knowledge_text import evidence_weight

    raw = "分图 3\n节点：甲、乙、乙\n标注：确认后流转到下一环节、确认、同意"
    pos = [{"ocr_source": "vision", "figure_part": 3, "figure_type": "flowchart"}]
    cleaned = reading_text(raw, pos)
    assert "节点：甲、乙、乙" in cleaned and "下一环节\n" in cleaned
    assert cleaned.splitlines()[-1].endswith("同意")
    assert reading_text(raw, []) == raw
    items = "• 手机提醒\n• 邮件提醒"
    question = "支持哪几种提醒渠道？"
    assert evidence_weight(question, [{}], items) > evidence_weight(question, [{}], "提醒渠道可配置")
    assert evidence_weight("如何修改提醒渠道？", [{}], items) == 1
    assert evidence_weight(question, [{}], "• 单独一项") == 1
    assert evidence_weight(question, [{}], "1.25 元\n2.55 元") == 1
