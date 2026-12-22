"""复核顺序、来源与图表结构不能被模型输出覆盖。"""

from pathlib import Path
from time import monotonic

import pytest
from PIL import Image

from app.services import knowledge_parsing as parsing
from app.services.image_understanding import ImagePolicy, ImageRuntime, Transcription
from app.services.knowledge_regions import Grid, Panel
from app.services.knowledge_review import ReviewQueue, read_nodes, read_table
from app.services.knowledge_visual import VisualParsingError
from app.services.model_discovery import MediaDraft


def _runtime() -> ImageRuntime:
    """测试仅使用本地替身。"""
    return ImageRuntime(policy=ImagePolicy(mode="smart"),
                        multimodal=MediaDraft(kind="多模态", model="vl", url="https://example.org/v1"))


def test_priority_and_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """先读图表和明显乱码，停止时仍保留原始 OCR。"""
    calls = []

    def record(image: Path, policy: ImagePolicy, model: MediaDraft, deadline: float, context: str) -> Transcription:
        """记录视觉请求顺序。"""
        calls.append(context)
        return Transcription(text="复核：" + context)

    monkeypatch.setattr(parsing, "understand", record)
    image = tmp_path / "image.png"
    Image.new("RGB", (250, 250), "white").save(image)
    runtime = _runtime()
    commands = parsing._OcrCommands("", "", "", runtime)
    queue = ReviewQueue(tmp_path, runtime)
    for key, text in [("截图", "短"), ("乱码", "ER a re S helloqwer" * 4), ("审批流程图", "A→B→C")]:
        assert queue.add(key, image, text, True, key)
    queue.add("截图", image, "短", True, "重复")
    parsing._run_reviews(commands, queue)
    assert set(calls[:2]) == {"审批流程图", "乱码"} and calls[2:] == ["截图"]
    assert list(queue.items) == ["截图", "乱码", "审批流程图"]
    assert queue.items["截图"].result.text == "复核：截图"
    commands.visual_seconds = parsing._SMART_VISUAL_SECONDS - 0.2
    value, model = parsing._review_image(commands, image, "短", True, monotonic() + 1)
    assert not model and not value.text and set(calls[:2]) == {"审批流程图", "乱码"} and calls[2:] == ["截图"]
    assert commands.fallback == {"budget"}


def test_split_node_names_are_validated() -> None:
    """只有本地确定的连线可用，不能把跨分区同名节点串成一条。"""
    panels = [Panel((0, 0, 100, 100), [(0, 0, 40, 20), (0, 80, 40, 100)], [(1, 0)])] * 2
    assert read_nodes("审批A | 审批B\n审批A|审批C", panels) == [["审批A", "审批B"], ["审批A", "审批C"]]
    for bad in ("A|B", "A|B\nA|B|C", "A|B\n?|C", "A|B\nA→D|C"):
        with pytest.raises(VisualParsingError):
            read_nodes(bad, panels)


def test_rectangular_table_rejects_column_drift() -> None:
    """不能用补空或删列掩盖单元格错位。"""
    grid = Grid((0, 0, 120, 180), 4, 3)
    raw = "步骤|角色|打回点\n校对||☐是\n审核|经理|☑是\n批准|总监|☑是"
    assert read_table(raw, grid)[1] == ["校对", "", "☐是"]
    blank = grid._replace(blank=((1, 1),))
    assert read_table(raw.replace("校对||", "校对|经理|"), blank)[1] == ["校对", "", "☐是"]
    for bad in (raw.replace("校对||", "校对|"), raw.replace("步骤", "步骤|名称"), raw + "\nX|Y|Z"):
        with pytest.raises(VisualParsingError):
            read_table(bad, grid)


def test_padding_outside_the_last_node_only() -> None:
    """有的服务将不等长节点排补齐，只有框外的空占位符可以忽略。"""
    panel = Panel((0, 0, 100, 100), [(0, 0, 40, 20), (0, 80, 40, 100)], [(1, 0)])
    assert read_nodes("甲|乙|?\n丙|丁|", [panel, panel]) == [["甲", "乙"], ["丙", "丁"]]
    for value in ["甲|?|乙", "甲|乙|丙", "甲|乙|？|丙", "甲|乙|丙|?", "甲|?"]:
        with pytest.raises(VisualParsingError):
            read_nodes(value, [panel])


def test_panel_evidence_is_separate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """分图的文字和解读共用局部坐标，反向线不能变成顺序链。"""
    from app.services import knowledge_review

    image = tmp_path / "image.png"
    Image.new("RGB", (400, 200), "white").save(image)
    runtime = _runtime()
    queue = ReviewQueue(tmp_path, runtime)
    ticket = queue.add("page-5", image, "甲→乙→丙", True, "审批流程图", [(0.25, 0.25, 0.75, 0.75)])
    assert ticket
    ticket.panels = [
        Panel((0, 0, 100, 100), [(0, 0, 40, 20), (0, 80, 40, 100)], [(1, 0)]),
        Panel((100, 0, 200, 100), [(100, 0, 140, 20), (100, 80, 140, 100)], []),
    ]
    replies = iter(["#1|甲、乙|撤回、撤回|撤回后回到原节点\n#2|交接、完成|-|-"])
    monkeypatch.setattr(knowledge_review, "request_image_text", lambda *_: next(replies))
    commands = parsing._OcrCommands("", "", "", runtime, figures=parsing.FigureStore(), queue=queue)
    slot = parsing._ReviewSlot(ticket, {"kind": "pdf", "page": 5, "figure_id": ticket.key}, [])
    result = list(parsing._ordered_chunks(iter([slot]), commands))
    assert [c.text for c in result] == [
        "分图 1\n节点：甲、乙\n标注：撤回\n说明：撤回后回到原节点",
        "分图 1 · 连线解读\n乙 → 甲", "分图 2\n节点：交接、完成",
    ]
    first, second, third = [c.positions[0] for c in result]
    assert [c.positions[0]["parent_id"] for c in parsing.structure_chunks(result)] == [1, 1, 2]
    assert first["ocr_source"] == "vision" and not first.get("generated")
    assert second["generated"] and not second.get("ocr")
    assert first["boxes"] == second["boxes"] == [[0.25, 0.25, 0.5, 0.75]]
    assert third["boxes"] == [[0.5, 0.25, 0.75, 0.75]]
    assert first["figure_id"] == second["figure_id"] != third["figure_id"]
    assert {first["figure_id"], third["figure_id"]} <= commands.figures.previews.keys()


def test_panel_partial_read_retains_local_evidence_without_unverified_edges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """节点映射不完整时保留说明和局部 OCR，不能猜测有向边。"""
    from app.services import knowledge_review

    image = tmp_path / "image.png"
    Image.new("RGB", (300, 200), "white").save(image)
    runtime = _runtime()
    queue = ReviewQueue(tmp_path, runtime)
    ticket = queue.add("page-3", image, "A→B→C", True, "流程图")
    assert ticket
    ticket.panels = [Panel((0, 0, 300, 200), [(10, 10, 110, 30), (10, 80, 110, 100)], [(0, 1)])]
    monkeypatch.setattr(knowledge_review, "request_image_text", lambda *_: "#1|?|转办|转办通过后直接到下一节点")
    assert runtime.multimodal
    ticket.result = knowledge_review.regional_review(ticket, runtime.multimodal, monotonic() + 50)
    ticket.model = "vl"
    ticket.local_panels = ["转办通过后直接到下一节点"]
    slot = parsing._ReviewSlot(ticket, {"kind": "pdf", "page": 3, "figure_id": ticket.key}, [])
    results = list(parsing._reviewed_chunks(slot))
    assert len(results) == 2
    assert "转办通过后直接到下一节点" in results[0].text
    assert results[1].positions[0]["ocr_source"] == "image"
    assert not any(chunk.positions[0].get("generated") for chunk in results)


def test_reading_table_and_reject_shift(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """行列校验失败保留 OCR，成功时正文可逐行回查。"""
    from app.services import knowledge_review

    image = tmp_path / "image.png"
    Image.new("RGB", (400, 200), "white").save(image)
    runtime = _runtime()
    table = "名称|签名|时限\n审核||1\n批准|乙|2"
    replies = iter([table, table.replace("审核||", "审核|")])
    monkeypatch.setattr(knowledge_review, "request_image_text", lambda *_: next(replies))
    for valid in (True, False):
        queue = ReviewQueue(tmp_path, runtime)
        ticket = queue.add("word", image, "表格", True, "审批")
        assert ticket
        ticket.grid = Grid((0, 0, 200, 100), 3, 3)
        commands = parsing._OcrCommands("", "", "", runtime, queue=queue)
        local = [parsing.ParsedKnowledgeChunk("本地结果", [{}])]
        slot = parsing._ReviewSlot(ticket, {"kind": "docx", "paragraph_start": 5, "image": 1}, local)
        result = list(parsing._ordered_chunks(iter([slot]), commands))
        if valid:
            assert result[0].positions[0]["image_row_end"] == 2
            assert result[0].positions[0]["layout_type"] == "image_table"
            assert "| 审核 |  | 1 |" in result[0].text
        else:
            assert result == local and commands.fallback == {"vision"}

def test_single_slow_page_does_not_starve_next_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """单页超时与整份文档预算不足分别处理，认证失败仍应立即停止。"""
    from app.core.errors import ApplicationError

    def slow(image: Path, policy: ImagePolicy, model: MediaDraft, deadline: float, context: str) -> Transcription:
        """只有第一张图超时。"""
        assert 0 < deadline - monotonic() <= 50
        if context == "慢":
            raise ApplicationError("MODEL_TIMEOUT", "超时", 504)
        return Transcription(text="第二张图")

    monkeypatch.setattr(parsing, "understand", slow)
    image = tmp_path / "img.png"
    Image.new("RGB", (250, 250), "white").save(image)
    runtime = _runtime()
    queue = ReviewQueue(tmp_path, runtime)
    first = queue.add("slow", image, "短文", True, "慢")
    next_one = queue.add("next", image, "短文", True, "正常")
    commands = parsing._OcrCommands("", "", "", runtime, queue=queue)
    parsing._run_reviews(commands, queue)
    assert first and not first.model and next_one and next_one.result.text == "第二张图"
    assert commands.fallback == {"vision"} and runtime.auth_warning == "超时"

def test_markdown_table_reading_retains_every_cell_and_caption(tmp_path: Path) -> None:
    """模型仅提供 Markdown 时，完整列能排版，缺列时必须保留原串供核查。"""
    from app.services.knowledge_review import Ticket

    header = "| 名称 | 负责人 | 时限 |"
    body = ["| 审核 |  | 1 |", "| 提交 | 张三 | 2 |"] * 12
    for malformed in (False, True):
        rows = body.copy()
        if malformed:
            rows[0] = "| 审核 | 1 |"
        table = "\n".join(["审批表", header, "| :--- | --- | ---: |", *rows, "附注：按工作日计"])
        ticket = Ticket("img", tmp_path, "", True, "正文", "noise", 10, model="vision",
                        result=Transcription(text=table))
        slot = parsing._ReviewSlot(ticket, {"kind": "docx", "image": 1}, [])
        limit = parsing._chunk_characters.set(256)
        try:
            chunks = list(parsing._reviewed_chunks(slot))
        finally:
            parsing._chunk_characters.reset(limit)
        tables = [c for c in chunks if c.positions[0].get("layout_type") == "image_table"]
        assert all(len(c.text) <= 256 for c in chunks)
        assert "审批表" in chunks[0].text and "附注：按工作日计" in chunks[-1].text
        if malformed:
            assert not tables and rows[0] in chunks[0].text
        else:
            assert len(tables) >= 2 and all(header in c.text for c in tables)
            assert all(c.positions[0]["table_source"] == "markdown" for c in tables)
            assert tables[-1].positions[0]["image_row_end"] == len(rows)
            assert [line for c in tables for line in c.text.splitlines() if line in rows] == rows

def test_architecture_cannot_split_a_short_label_or_warn_about_acronyms(tmp_path: Path) -> None:
    """展现层等短标签可换行，不能按长段重叠拆开单个组件。"""
    from app.services.knowledge_review import Ticket

    labels = ["展现层", "服务层", "SSO", "OA", "HR", "NSQ", "BPM", "......", "...", "......"]
    labels.extend(f"数据库服务器{i}" for i in range(43))
    ticket = Ticket("figure", tmp_path, "", True, "系统架构图", "diagram", 10, model="vision",
                    result=Transcription(text="\n".join(labels), figure_type="architecture"))
    slot = parsing._ReviewSlot(ticket, {"kind": "docx", "image": 1}, [])
    limit = parsing._chunk_characters.set(256)
    try:
        chunks = parsing.structure_chunks(list(parsing._reviewed_chunks(slot)))
    finally:
        parsing._chunk_characters.reset(limit)
    assert len(chunks) >= 2
    assert chunks[0].positions[0]["generated"] and "架构分层：展现层、服务层" in chunks[0].text
    assert [line for c in chunks if c.positions[0].get("ocr") for line in c.text.splitlines()[1:]] == labels
    assert all(c.positions[0].get("figure_type") == "architecture" for c in chunks)
    assert not any(c.positions[0].get("ocr_warning") for c in chunks)

def test_focus_is_supplement_not_full_page_replacement(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """局部优先只用于有明确彩色标注的混排截图，识别结果不应让原有 OCR 丢失。"""
    from PIL import ImageDraw

    from app.services import knowledge_review

    path = tmp_path / "image.png"
    image = Image.new("RGB", (600, 360), "white")
    pen = ImageDraw.Draw(image)
    pen.rectangle((65, 54, 180, 138), outline="#fe5555", width=3)
    pen.rectangle((352, 195, 480, 253), outline="#fe5555", width=3)
    image.save(path)
    runtime = _runtime()
    queue = ReviewQueue(tmp_path, runtime)
    noise = "ER ER abc ER 123 2024-01-02 08:12 标注区域外的本地记录" * 10
    boxes = [(0.05, 0.1, 0.45, 0.4), (0.5, 0.5, 0.9, 0.9)]
    ticket = queue.add("page-12", path, noise, True, "操作手册", boxes)
    assert ticket and len(ticket.marks) == 2
    form = queue.add("regular", path, "ER ER abc ER 123 普通表单" * 10, True, "操作手册", boxes)
    assert form and not form.marks
    queue.items.pop("regular")
    scan = queue.add("page-13", path, noise, False, "")
    assert scan and not scan.marks
    hints: list[str] = []

    def identify(data: bytes, prompt: str, model: MediaDraft, deadline: float, limit: int) -> str:
        """只允许图表解读模式附加邻近原文，OCR 噪声不得拼进提示。"""
        hints.append(prompt)
        return "1|列表|保存|保存\n2|取消"

    monkeypatch.setattr(knowledge_review, "request_image_text", identify)
    commands = parsing._OcrCommands("", "", "", runtime, queue=queue)
    origin = {"kind": "pdf", "page": 12}
    slot = parsing._ReviewSlot(ticket, origin, [parsing.ParsedKnowledgeChunk(noise, [{**origin, "ocr": True}])])
    queue.items.pop("page-13")
    chunks = list(parsing._ordered_chunks(iter([slot]), commands))
    assert [c.text for c in chunks] == ["列表、保存", "取消", noise]
    first, second, last = [chunk.positions[0] for chunk in chunks]
    assert first["layout_type"] == "highlight" and first["boxes"] != second["boxes"]
    assert last["ocr"] and not last.get("visual_model")
    assert "操作手册" in hints[0] and noise not in hints[0]
    runtime.policy.charts = False
    isolated = ReviewQueue(tmp_path, runtime)
    assert isolated.add("plain", path, noise, True, "操作手册", boxes)
    parsing._run_reviews(parsing._OcrCommands("", "", "", runtime, queue=isolated), isolated)
    assert "操作手册" not in hints[1]


def test_architecture_does_not_invent_directions() -> None:
    """图中无可靠的箭线证据时，不能保留模型自行解释的方向。"""
    from app.services.knowledge_figures import figure_notes

    value = Transcription(text="展现层\n网页\n应用层\n服务层\n存储层\n数据库", figure_type="architecture",
                          description="应用层从左到右依次调用存储层")
    notes, info = figure_notes(value)
    assert notes == "架构分层：展现层、应用层、服务层、存储层"
    assert "方向" not in notes and info["figure_type"] == "architecture"
    value.text = "网页\n数据库"
    assert not figure_notes(value)[0]


@pytest.mark.parametrize("review", [True, False])
def test_confirmed_grid_routes_to_multimodal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, review: bool,
) -> None:
    """有真实网格才提升到多模态，不能让普通 OCR 或关闭的复核开关吞掉独立表格授权。"""
    from PIL import ImageDraw

    from app.services import knowledge_review

    path = tmp_path / "grid.png"
    image = Image.new("RGB", (800, 400), "white")
    pen = ImageDraw.Draw(image)
    for x in (100, 250, 400, 700):
        pen.line((x, 80, x, 320), fill="#ccc")
    for y in (80, 140, 200, 260, 320):
        pen.line((100, y, 700, y), fill="#ccc")
        if y < 320:
            pen.rectangle((115, y + 16, 136, y + 35), fill="black")
    image.save(path)
    runtime = _runtime()
    runtime.policy = ImagePolicy(mode="custom", review=review)
    runtime.ocr = MediaDraft(kind="OCR", model="ocr", url="https://example.org/v1")
    queue = ReviewQueue(tmp_path, runtime)
    grid = queue.add("grid", path, "步骤名称", True, "")
    assert grid and grid.grid
    captured: list[str] = []

    def transcribe(data: bytes, prompt: str, model: MediaDraft, deadline: float, limit: int) -> str:
        """检验实际发送给了哪个模型，同时保持测试离线。"""
        captured.append(model.kind)
        return "步骤||\n校对||\n审核||\n批准||"

    monkeypatch.setattr(knowledge_review, "request_image_text", transcribe)
    parsing._run_reviews(parsing._OcrCommands("", "", "", runtime, queue=queue), queue)
    assert captured == ["多模态"] and grid.model == "vl"
    runtime.policy.tables = False
    plain = queue.add("normal", path, "步骤名称", True, "")
    assert (plain is not None and plain.grid is None) if review else plain is None
    runtime.policy = ImagePolicy()
    assert queue.add("never", path, "步骤名称", True, "") is None


def test_layered_diagram_requests_transcription_without_duplicate_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """多层图只转录一次，避免模型再复述全图挤占其他图的时间。"""
    from app.services import image_understanding

    image = tmp_path / "layers.png"
    Image.new("RGB", (400, 300), "white").save(image)
    prompts: list[tuple[str, int | None]] = []

    def record(
        data: bytes, prompt: str, model: MediaDraft, deadline: float, max_tokens: int | None = None,
    ) -> str:
        """记录实际请求的内容边界。"""
        prompts.append((prompt, max_tokens))
        return r'{"figure_type":"architecture","text":"应用层：报表、管理\n服务层：消息、搜索"}'

    monkeypatch.setattr(image_understanding, "request_image_text", record)
    runtime = _runtime()
    model = runtime.multimodal
    assert model
    hint = "管理平台 / 系统基于多层架构设计，如下图示。"
    result = image_understanding.understand(image, runtime.policy, model, monotonic() + 20, hint)
    assert result.figure_type == "architecture" and "应用层：报表" in result.text
    assert "层名" in prompts[0][0] and "edges" not in prompts[0][0] and "description" not in prompts[0][0]
    assert "图标" in prompts[0][0]
    assert prompts[0][1] and prompts[0][1] <= 1200
    runtime.policy.charts = False
    value = image_understanding.understand(image, runtime.policy, model, monotonic() + 20, hint)
    assert value.figure_type == "other" and "层名" not in prompts[1][0]
    assert "管理平台" not in prompts[1][0]


def test_screen_ocr_falls_back_for_the_whole_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """任意一张截图失败时继续使用整页结果，不暴露半页新图或残缺文本。"""
    from app.services.knowledge_figures import FigureStore

    path = tmp_path / "page.png"
    Image.new("RGB", (600, 450), "white").save(path)
    boxes = [(0.1, 0.1, 0.48, 0.8), (0.5, 0.11, 0.9, 0.8)]
    commands = parsing._OcrCommands("", "tesseract", "chi_sim", layout_enabled=True, figures=FigureStore())
    calls = 0

    def recognize(argv: list[str], label: str, deadline: float, limit: int) -> None:
        """模拟右侧截图超时。"""
        nonlocal calls
        calls += 1
        if calls > 1:
            raise parsing.KnowledgeParsingError("超时")
        Path(argv[2]).with_suffix(".tsv").write_text(
            "\n".join(f"5\t1\t{i}\t1\t1\t1\t10\t{i * 32}\t120\t20\t90\t字段{i}" for i in range(1, 6)),
            encoding="utf-8",
        )

    monkeypatch.setattr(parsing, "_run_ocr_program", recognize)
    assert not parsing._screen_chunks(commands, path, 3, boxes, monotonic() + 100, "原始文字")
    assert calls >= 2
    assert commands.figures and not commands.figures.previews
    assert list(tmp_path.iterdir()) == [path]


def test_mixed_pdf_review_keeps_malformed_table_raw_for_comparison(tmp_path: Path) -> None:
    """部分错列的 PDF 图片表格保留重复空行和分隔线，普通重复标题仍去重。"""
    from app.services.knowledge_review import Ticket

    rows = ["| 角色 | 期限 |", "| --- | --- |", "| 开始 | 1 |", "| 空缺 |", "| 开始 | 1 |", "|  |  |"]
    result = Transcription(text="\n".join(["审批流程", *rows, "附注", "附注"]))
    ticket = Ticket("p", tmp_path, "", True, "审批流程", "noise", 10, model="vision", result=result)
    slot = parsing._ReviewSlot(ticket, {"kind": "pdf", "page": 1}, [], "审批流程")
    chunks = list(parsing._reviewed_chunks(slot))
    assert all(c.positions[0].get("layout_type") != "image_table" for c in chunks)
    assert [line for chunk in chunks for line in chunk.text.splitlines()] == [*rows, "附注"]
