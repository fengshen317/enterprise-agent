"""以实际文件字节验证原生解析、引用位置及覆盖缺口。"""

import subprocess
from collections.abc import Mapping
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from openpyxl import Workbook  # type: ignore[import-untyped]
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.services import knowledge_parsing
from app.services.image_understanding import ImagePolicy, ImageRuntime, Transcription
from app.services.knowledge_parsing import KnowledgeParsingError, parse_knowledge_document
from app.services.knowledge_visual import VisualPage, VisualRegion
from app.services.model_discovery import MediaDraft


def _package(parts: Mapping[str, str | bytes]) -> bytes:
    """构造 XML 格式的 Office 原件容器。"""
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        for path, payload in parts.items():
            archive.writestr(path, payload)
    return buffer.getvalue()


def _pdf(*streams: bytes) -> bytes:
    """制作可提取文字、纯图形和空白页的真实 PDF。"""
    writer = PdfWriter()
    for data in streams:
        page = writer.add_blank_page(width=300, height=300)
        if not data:
            continue
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                 NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({
            NameObject("/F1"): font,
        })})
        stream = DecodedStreamObject()
        stream.set_data(data)
        page[NameObject("/Contents")] = stream
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def test_markdown_keeps_hierarchy_line_locations_and_code() -> None:
    """使用 Markdown 章节、原始行号和代码围栏分组。"""
    source = "安全规程\n====\n\n第一条。\n\n## 点检事项\n```\n# 这是代码\n```\n\n点检标准。"
    chunks = parse_knowledge_document("规程.MD", source.encode())
    assert len(chunks) == 2
    assert chunks[0].positions == [{"kind": "text", "section": "安全规程", "line_start": 1, "line_end": 4}]
    assert chunks[1].positions == [{"kind": "text", "section": "安全规程 / 点检事项", "line_start": 6, "line_end": 11}]
    assert "# 这是代码" in chunks[1].text
    assert parse_knowledge_document("代码.md", b"## C# ##\nExample")[0].positions == [
        {"kind": "text", "section": "C#", "line_start": 1, "line_end": 2},
    ]


@pytest.mark.parametrize("body", ["甲" * 901, ("重复句。\n另一个完整句子。 " * 100).strip(), "a" * 512 + "  b" * 200])
def test_fulltext_preserves_long_source_without_index_overlap(body: str) -> None:
    """切片边界由引擎提供，重复句不可通过字符串猜测删去。"""
    raw = body.encode()
    baseline = parse_knowledge_document("样本.txt", raw)
    chunks = parse_knowledge_document("样本.txt", raw, capture_fulltext=True)
    assert [c.text for c in chunks] == [c.text for c in baseline]
    parts = []
    for i, c in enumerate(chunks):
        pos = c.positions[0]
        assert isinstance(pos, dict)
        assert bool(pos.get("fulltext_continue")) == bool(i)
        parts.append(pos.get("fulltext_body", c.text))
    assert "".join(parts) == body


def test_fulltext_visual_page_preserves_source_and_single_heading() -> None:
    """视觉转录的长段按准确边界续接，索引补充的重复标题不能混入全文。"""
    text = "流程图节点与处理意见。 " * 109 + "结束"
    page = VisualPage(width=600, height=800, model="test", regions=[
        VisualRegion(label="title", text="检验步骤", order=0, bbox=(0, 0, 600, 40)),
        VisualRegion(label="text", text=text, order=1, bbox=(0, 40, 600, 600)),
    ])
    token = knowledge_parsing._capture_fulltext.set(True)
    try:
        chunks = list(knowledge_parsing._visual_pdf_chunks(page, {"page": 1}, ""))
    finally:
        knowledge_parsing._capture_fulltext.reset(token)
    assert len(chunks) > 2
    result = ""
    for chunk in chunks:
        pos = chunk.positions[0]
        assert isinstance(pos, dict)
        if result and not pos.get("fulltext_continue"):
            result += "\n"
        result += pos.get("fulltext_body", chunk.text)
    assert result == "检验步骤\n" + text


def test_plain_text_uses_bom_fallback_and_overlapping_limits() -> None:
    """解码中文本地文件并在超长行切分后保留文本和同一原行位置。"""
    source = "甲" * 505 + "交界文本" + "乙" * 700 + "尾部"
    chunks = parse_knowledge_document("规程.txt", source.encode("gb18030"))
    assert len(chunks) == 3
    assert all(len(chunk.text) <= 512 for chunk in chunks)
    assert chunks[0].text[-64:] == chunks[1].text[:64]
    assert chunks[-1].text.endswith("尾部")
    assert all(chunk.positions == [{"kind": "text", "line_start": 1, "line_end": 1}] for chunk in chunks)
    assert parse_knowledge_document("说明.txt", "确认编码".encode("utf-16"))[0].text == "确认编码"


def test_native_chunk_settings_change_actual_output_without_leaking_to_next_run() -> None:
    """同一原件使用库级配置实际改变分块，下一次解析恢复默认值。"""
    source = ("设备点检记录。" * 120).encode()
    short = parse_knowledge_document("点检.txt", source, max_chunk_characters=256,
                                     long_span_overlap_characters=16)
    long = parse_knowledge_document("点检.txt", source, max_chunk_characters=1024,
                                    long_span_overlap_characters=32)
    default = parse_knowledge_document("点检.txt", source)
    assert len(short) > len(long)
    assert max(len(chunk.text) for chunk in short) <= 256
    assert max(len(chunk.text) for chunk in long) <= 1024
    assert max(len(chunk.text) for chunk in default) <= 512


def test_pdf_keeps_page_numbers_and_allows_blank_pages() -> None:
    """跨页文本按照实际页码定位，空白页不进入索引。"""
    content = _pdf(b"BT /F1 12 Tf 50 250 Td (Page one) Tj ET", b"", b"BT /F1 12 Tf 50 250 Td (Page three) Tj ET")
    chunks = parse_knowledge_document("设备.pdf", content)
    assert [(chunk.text, chunk.positions) for chunk in chunks] == [
        ("Page one", [{"kind": "pdf", "page": 1}]),
        ("Page three", [{"kind": "pdf", "page": 3}]),
    ]


def test_pdf_heading_boundaries() -> None:
    """验证同页不同章节不会混合，标题不重复写入。"""
    content = _pdf(b"BT /F1 12 Tf 50 250 Td (1. Setup) Tj 0 -25 Td (2. Result) Tj ET")
    chunks = parse_knowledge_document("guide.pdf", content, structured=True)
    assert [chunk.text for chunk in chunks] == ["1. Setup", "2. Result"]
    assert [chunk.positions for chunk in chunks] == [
        [{"kind": "pdf", "page": 1, "section": title, "parent_id": index}]
        for index, title in enumerate(["1. Setup", "2. Result"], 1)
    ]


def test_pdf_rejects_partial_coverage_when_painted_page_lacks_text() -> None:
    """指定需要 OCR 的页，混合 PDF 不会只索引可以提取的部分。"""
    content = _pdf(b"BT /F1 12 Tf 50 250 Td (Page one) Tj ET", b"0 0 50 50 re f")
    with pytest.raises(KnowledgeParsingError, match=r"第 2 页.*OCR"):
        parse_knowledge_document("扫描.pdf", content)


def test_pdf_footer_alone_does_not_hide_missing_scan_text() -> None:
    """扫描正文加数字页脚仍须 OCR，文本层页脚不计作扫描覆盖。"""
    content = _pdf(b"BT /F1 12 Tf 50 250 Td (Page 1) Tj ET BI /W 1 /H 1 /CS /RGB /BPC 8 ID \xff\x00\x00\nEI\n")
    with pytest.raises(KnowledgeParsingError, match=r"第 1 页.*OCR"):
        parse_knowledge_document("扫描.pdf", content)


def test_ocr_calls_bounded_programs_only_for_uncovered_pdf_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """原生页不启动 OCR，扫描页附带来源和正常 PDF 页号。"""
    content = _pdf(b"BT /F1 12 Tf 50 250 Td (First page) Tj ET", b"0 0 50 50 re f", b"")
    calls: list[list[str]] = []

    def run(argv: list[str], **options: object) -> subprocess.CompletedProcess[bytes]:
        """替代本机命令，只验证识别参数、输出取回及临时目录清理。"""
        calls.append(argv)
        assert options.get("check") is True
        assert 0 < float(str(options["timeout"])) <= 25
        if argv[0] == "pdftoppm":
            assert argv[1:7] == ["-f", "2", "-l", "2", "-scale-to", "2400"]
            assert Path(argv[-2]).read_bytes() == content
            Path(argv[-1]).with_suffix(".png").write_bytes(b"rendered")
        else:
            assert argv[0] == "tesseract"
            assert argv[-2:] == ["-l", "chi_sim+eng"]
            assert Path(argv[1]).read_bytes() == b"rendered"
            Path(argv[2]).with_suffix(".txt").write_text("第 2 页 扫 描 文 字", encoding="utf-8")
        return subprocess.CompletedProcess(argv, returncode=0)

    monkeypatch.setattr(knowledge_parsing.subprocess, "run", run)
    chunks = parse_knowledge_document("扫描.pdf", content, tesseract_command="tesseract", pdftoppm_command="pdftoppm")
    assert len(calls) == 2
    assert chunks[0].positions == [{"kind": "pdf", "page": 1}]
    assert chunks[1].positions == [{"kind": "pdf", "page": 2, "ocr": True}]
    assert chunks[1].text == "第 2 页扫描文字"
    assert not Path(calls[0][-1]).parent.exists()


def test_ocr_timeout_reports_exact_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """识别超时时不返回已提取的片段，并清除临时原件。"""
    temp_dirs: list[Path] = []

    def run(argv: list[str], **options: object) -> subprocess.CompletedProcess[bytes]:
        """模拟受控命令超时。"""
        temp_dirs.append(Path(argv[-1]).parent)
        raise subprocess.TimeoutExpired(argv, float(str(options["timeout"])))

    monkeypatch.setattr(knowledge_parsing.subprocess, "run", run)
    with pytest.raises(KnowledgeParsingError, match="第 1 页 OCR 超时"):
        parse_knowledge_document("扫描.pdf", _pdf(b"0 0 50 50 re f"),
                                 tesseract_command="tesseract", pdftoppm_command="pdftoppm")
    assert temp_dirs and not temp_dirs[0].exists()


def _runtime() -> ImageRuntime:
    """深度模式应优先选用已绑定的多模态服务。"""
    return ImageRuntime(policy=ImagePolicy(mode="deep"),
                        multimodal=MediaDraft(kind="多模态", model="image-test", url="https://example.org/v1"))


def test_mixed_pdf_ocr_only_adds_text_missing_from_the_visible_text_layer(monkeypatch: pytest.MonkeyPatch) -> None:
    """同页有原生文字和位图时补充 OCR，并保留原本的段落和页码。"""
    image_page = BytesIO()
    with Image.new("RGB", (300, 300), "white") as image:
        image.save(image_page, format="PDF")
    writer = PdfWriter()
    page = writer.add_page(PdfReader(image_page).pages[0])
    page.merge_page(PdfReader(BytesIO(_pdf(b"BT /F1 12 Tf 30 250 Td (Normal heading) Tj ET"))).pages[0])
    output = BytesIO()
    writer.write(output)

    def recognize(*args: object) -> str:
        """模拟 OCR 同时读到文字层标题和截图里的参数。"""
        return "Normal heading.\nImage-only setpoint 85 C"

    monkeypatch.setattr(knowledge_parsing, "_ocr_pdf_page", recognize)
    chunks = parse_knowledge_document("混合.pdf", output.getvalue(), tesseract_command="ocr", pdftoppm_command="render")

    assert [chunk.text for chunk in chunks] == ["Normal heading", "Image-only setpoint 85 C"]
    assert chunks[1].positions == [{"kind": "pdf", "page": 1, "ocr": True, "ocr_source": "image"}]

    monkeypatch.setattr(knowledge_parsing, "_render_pdf_page", lambda _, source, *args: source.parent / "page.png")
    monkeypatch.setattr(knowledge_parsing, "understand",
                        lambda *_: Transcription(text="Normal heading\n温度 85", description="温度趋势图"))
    reviewed = parse_knowledge_document("图文.pdf", output.getvalue(), tesseract_command="ocr",
                                        pdftoppm_command="render", image_runtime=_runtime())
    assert len(reviewed) == 3
    assert reviewed[0].positions[0]["generated"]
    assert reviewed[1].text == "Normal heading"
    assert reviewed[2].text == "温度 85"
    assert reviewed[2].positions[0]["visual_model"] == "image-test"


def test_word_image_ocr_uses_visible_crop_and_preserves_paragraph_and_table_locations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Word 使用实际嵌入关系，重复图片只识别一次且保留两处位置。"""
    bitmap = BytesIO()
    with Image.new("RGB", (400, 200), "white") as image:
        image.save(bitmap, format="PNG")
    picture = ('<w:drawing><pic:pic><pic:blipFill><a:blip r:embed="rIdImage"/>'
               '<a:srcRect l="25000" r="25000"/></pic:blipFill></pic:pic></w:drawing>')
    paragraph = f'<w:p><w:r>{picture}</w:r></w:p>'
    content = _package({
        "word/document.xml": '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><w:body>'
        '<w:p><w:r><w:t>正文保持</w:t></w:r></w:p>' + paragraph +
        f'<w:tbl><w:tr><w:tc>{paragraph}</w:tc></w:tr></w:tbl></w:body></w:document>',
        "word/_rels/document.xml.rels": '<Relationships><Relationship Id="rIdImage" '
        'Target="media/setpoint.png"/></Relationships>',
        "word/media/setpoint.png": bitmap.getvalue(),
    })
    calls: list[Path] = []

    def recognize(commands: object, image: Path, label: str, deadline: float) -> str:
        """只识别裁剪后保留在文档里的图片像素。"""
        with Image.open(image) as visible:
            assert visible.size == (200, 200)
        calls.append(image)
        return "图片专属参数 73"

    monkeypatch.setattr(knowledge_parsing, "_recognize_image", recognize)
    chunks = parse_knowledge_document("插图.docx", content, tesseract_command="ocr")
    assert chunks[0].text == "正文保持"
    assert len(calls) == 1 and not calls[0].exists()
    first, second = chunks[1:]
    assert first.positions == [{"kind": "docx", "paragraph_start": 2, "paragraph_end": 2,
                                "image": 1, "ocr": True, "ocr_source": "image"}]
    assert second.positions == [{"kind": "docx", "table": 1, "row_start": 1, "row_end": 1,
                                 "image": 1, "ocr": True, "ocr_source": "image"}]
    assert second.text.endswith("图片专属参数 73")
    monkeypatch.setattr(knowledge_parsing, "understand", lambda *_: Transcription(text="复核 73", description="图示"))
    reviewed = parse_knowledge_document("插图.docx", content, tesseract_command="ocr", image_runtime=_runtime())
    assert len(reviewed) == 5
    assert reviewed[1].positions[0]["generated"]
    assert reviewed[2].positions[0]["paragraph_start"] == 2
    assert reviewed[4].positions[0]["table"] == 1
    assert reviewed[4].text.endswith("复核 73")


def test_toc_not_a_heading() -> None:
    """目录里的章节号和页码不应成为正文父节点。"""
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    content = _package({
        "word/document.xml": f'<w:document xmlns:w="{ns}"><w:body>'
        '<w:p><w:pPr><w:pStyle w:val="TOC2"/></w:pPr><w:r><w:t>1.1 审批</w:t><w:tab/><w:t>3</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>第一章 管理</w:t></w:r></w:p></w:body></w:document>',
    })
    toc, body = parse_knowledge_document("管理.docx", content, structured=True)
    assert "审批" in toc.text and isinstance(toc.positions[0], dict) and "section" not in toc.positions[0]
    assert "管理" in body.text


def test_pdf_readable_wrapping() -> None:
    """版心折行可恢复，标题、条目和截图原始换行要保留。"""
    text = (
        "©示例 版权所有 3\n3. 提醒\n系统将证书纳入台账管理，可按证书类型设置\n"
        "提前预警天数，降低因人工记忆偏差造成的漏提\n醒风险。\n（一）对象\n• 负责人"
    )
    chunks = list(knowledge_parsing._pdf_sections(text, {"kind": "pdf", "page": 4}))
    assert len(chunks) == 1
    assert "设置提前" in chunks[0].text and "漏提醒风险。\n（一）对象\n• 负责人" in chunks[0].text
    assert {"page": 4, "kind": "pdf", "running_header": "©示例 版权所有 3", "section": "3. 提醒"} in chunks[0].positions
    raw = "这是表格左侧字段的文字 | 这是右侧字段的文字\n下一行\n\n这是一个独立的段落即使它没有句末标点\n\n下一段"
    assert "文字\n下一行" in next(knowledge_parsing._pdf_sections(raw, {"kind": "pdf"})).text
    assert "标点下一段" not in next(knowledge_parsing._pdf_sections(raw, {"kind": "pdf"})).text
    assert "漏提\n醒" in list(knowledge_parsing._pdf_sections(text, {"kind": "pdf", "ocr": True}))[-1].text


def test_docx_numbered_structure() -> None:
    """无样式编号也应保留父级路径与段落号。"""
    xml = '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
    for line in ("第一章 规范", "1.1 检验", "检查记录", "1.2 复核"):
        xml += f"<w:p><w:r><w:t>{line}</w:t></w:r></w:p>"
    content = _package({"word/document.xml": xml + "</w:body></w:document>"})
    chunks = parse_knowledge_document("规范.docx", content, structured=True)
    assert len(chunks) == 3
    assert chunks[1].text == "章节：第一章 规范 / 1.1 检验\n检查记录"
    assert chunks[1].positions == [{"kind": "docx", "section": "第一章 规范 / 1.1 检验",
                                    "paragraph_start": 2, "paragraph_end": 3, "parent_id": 2}]


def test_docx_preserves_body_order_styles_and_table_rows() -> None:
    """验证 Word 正文和表格顺序、通过样式继承识别的标题。"""
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    content = _package({
        "word/document.xml": f'<w:document xmlns:w="{ns}"><w:body>'
        '<w:p><w:pPr><w:pStyle w:val="Custom"/></w:pPr><w:r><w:t>巡检规定</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>设备停机</w:t><w:br/><w:t>确认安全</w:t></w:r></w:p>'
        '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>检查项</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>阈值</w:t></w:r></w:p></w:tc></w:tr>'
        '<w:tr><w:tc><w:p><w:r><w:t>温度</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>40 °C</w:t></w:r></w:p><w:p><w:r><w:t>需复核</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
        '<w:p><w:r><w:t>签字确认</w:t></w:r></w:p></w:body></w:document>',
        "word/styles.xml": f'<w:styles xmlns:w="{ns}">'
        '<w:style w:styleId="Base"><w:name w:val="标题 1"/></w:style>'
        '<w:style w:styleId="Custom"><w:basedOn w:val="Base"/></w:style></w:styles>',
    })
    first, table, last = parse_knowledge_document("巡检.docx", content)
    assert "设备停机\n确认安全" in first.text
    assert first.positions == [{"kind": "docx", "section": "巡检规定", "paragraph_start": 1, "paragraph_end": 2}]
    assert "温度 | 40 °C；需复核" in table.text
    assert table.positions == [{"kind": "docx", "section": "巡检规定", "table": 1, "row_start": 1, "row_end": 2}]
    assert last.positions == [{"kind": "docx", "section": "巡检规定", "paragraph_start": 3, "paragraph_end": 3}]


def test_csv_keeps_physical_rows_columns_and_repeated_labels() -> None:
    """跨物理行的 CSV 单元格不丢内容，重复表头不作为一条数据。"""
    data = '编号;说明\r\n001;"温度高;\r\n停机"\r\n\r\n编号;说明\r\n007;检查\r\n'
    first, last = parse_knowledge_document("记录.csv", data.encode("utf-8-sig"))
    assert "A列 编号：001" in first.text
    assert "温度高;\r\n停机" in first.text
    assert first.positions == [{"kind": "csv", "row_start": 1, "row_end": 3, "column_start": 1, "column_end": 2}]
    assert "A列 编号：007" in last.text
    assert last.positions == [{"kind": "csv", "row_start": 6, "row_end": 6, "column_start": 1, "column_end": 2}]


def test_xlsx_uses_display_cache_merges_and_corrects_wrong_dimensions() -> None:
    """缓存值、未计算公式、合并表头及工作表原始行号可分别验证。"""
    workbook = Workbook()
    first_sheet = workbook.active
    first_sheet.title = "甲表"
    first_sheet.append(["设备", "检测项", None, "无缓存", "有缓存"])
    first_sheet.merge_cells("B1:C1")
    first_sheet.append(["001", "温度", "压力", "=1+1", "=3+4"])
    second_sheet = workbook.create_sheet("乙表")
    second_sheet.append(["编号", "阈值"])
    second_sheet.append(["01A", 60])
    buffer = BytesIO()
    workbook.save(buffer)
    modified = BytesIO()
    with ZipFile(buffer) as original, ZipFile(modified, "w") as target:
        for path in original.namelist():
            entry = original.read(path)
            if path == "xl/worksheets/sheet1.xml":
                entry = entry.replace(b'<dimension ref="A1:E2"', b'<dimension ref="A1"')
                entry = entry.replace(b"<f>3+4</f><v></v>", b"<f>3+4</f><v>7</v>")
            target.writestr(path, entry)
    first, second = parse_knowledge_document("盘点.xlsx", modified.getvalue())
    assert all(phrase in first.text for phrase in (
        "A列 设备：001", "B列 检测项：温度", "C列 检测项：压力", "D列 无缓存：[公式缺少缓存值]", "E列 有缓存：7",
    ))
    assert "=1+1" not in first.text
    assert first.positions == [{"kind": "xlsx", "sheet": "甲表", "row_start": 1, "row_end": 2,
                                "column_start": 1, "column_end": 5}]
    assert second.positions == [{"kind": "xlsx", "sheet": "乙表", "row_start": 1, "row_end": 2,
                                 "column_start": 1, "column_end": 2}]


def test_pptx_uses_presentation_order() -> None:
    """按演示文稿定义的顺序定位幻灯片，文件名排序不影响页码。"""
    p = "http://schemas.openxmlformats.org/presentationml/2006/main"
    a = "http://schemas.openxmlformats.org/drawingml/2006/main"
    r = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    content = _package({
        "ppt/presentation.xml": f'<p:presentation xmlns:p="{p}" xmlns:r="{r}"><p:sldIdLst>'
        '<p:sldId r:id="second"/><p:sldId r:id="first"/></p:sldIdLst></p:presentation>',
        "ppt/_rels/presentation.xml.rels": '<Relationships><Relationship Id="first" Target="slides/slide1.xml"/>'
        '<Relationship Id="second" Target="slides/slide2.xml"/></Relationships>',
        "ppt/slides/slide1.xml": f'<p:sld xmlns:p="{p}" xmlns:a="{a}"><a:p><a:t>第二页</a:t></a:p></p:sld>',
        "ppt/slides/slide2.xml": f'<p:sld xmlns:p="{p}" xmlns:a="{a}"><a:p><a:t>第一页</a:t></a:p></p:sld>',
    })
    chunks = parse_knowledge_document("介绍.pptx", content)
    assert [chunk.text for chunk in chunks] == ["第一页", "第二页"]
    assert [chunk.positions for chunk in chunks] == [[{"kind": "pptx", "slide": 1}], [{"kind": "pptx", "slide": 2}]]


def test_html_and_email_extract_only_body_text() -> None:
    """HTML 保留可读正文，邮件优先采用纯文本版本并跳过附件。"""
    html = b"<html><head><title>hidden</title></head><body><script>alert(1)</script><p>Safe text</p></body></html>"
    assert parse_knowledge_document("网页.html", html)[0].text == "Safe text"
    message = (b"From: user@example.net\r\nSubject: Work order\r\nMIME-Version: 1.0\r\n"
               b'Content-Type: multipart/alternative; boundary="parts"\r\n\r\n'
               b"--parts\r\nContent-Type: text/html\r\n\r\n<p>HTML variant</p>\r\n"
               b"--parts\r\nContent-Type: text/plain\r\n\r\nOriginal body\r\n--parts--\r\n")
    chunk = parse_knowledge_document("工单.eml", message)[0]
    assert "Subject：Work order" in chunk.text
    assert "Original body" in chunk.text
    assert "HTML variant" not in chunk.text
    assert chunk.positions == [{"kind": "eml", "part": "body"}]


@pytest.mark.parametrize(("filename", "content", "message"), [
    ("旧表.xls", b"binary", "暂不支持"),
    ("坏件.docx", b"invalid zip", "内容无法读取"),
    ("伪件.pdf", b"invalid pdf", "与 PDF 格式不符"),
    ("空白.txt", b" \n ", "没有可用于建立索引"),
    ("二进制.txt", b"detected\x00binary", "控制字符"),
])
def test_reports_unsupported_corrupt_or_empty_documents(filename: str, content: bytes, message: str) -> None:
    """输入错误能够从后台任务上读取可诊断的失败说明。"""
    with pytest.raises(KnowledgeParsingError, match=message):
        parse_knowledge_document(filename, content)


def test_exceeding_chunk_limit_cannot_publish_partial_output(monkeypatch: pytest.MonkeyPatch) -> None:
    """片段预算用尽时中止构建，不返回可被误发布的前缀。"""
    monkeypatch.setattr(knowledge_parsing, "_MAX_CHUNKS", 1)
    with pytest.raises(KnowledgeParsingError, match="超过 1 个片段"):
        parse_knowledge_document("过长.txt", ("长" * 2000).encode())


def test_word_merged_grid() -> None:
    """原始分块保留，阅读版可恢复横跨两列及纵跨两行的单元格。"""
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    content = _package({
        "word/document.xml": f'<w:document xmlns:w="{ns}"><w:body><w:tbl>'
        '<w:tr><w:tc><w:tcPr><w:gridSpan w:val="2"/><w:vMerge w:val="restart"/></w:tcPr>'
        '<w:p><w:r><w:t>模块</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>一</w:t></w:r></w:p></w:tc></w:tr>'
        '<w:tr><w:tc><w:tcPr><w:gridSpan w:val="2"/><w:vMerge/></w:tcPr><w:p/></w:tc>'
        '<w:tc><w:p><w:r><w:t>二</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>',
    })
    chunk, = parse_knowledge_document("模块.docx", content, structured=True)
    assert chunk.positions[0]["cells"] == [
        [1, 1, 2, 2, "模块"], [1, 3, 1, 1, "一"], [2, 3, 1, 1, "二"],
    ]


def test_overlap_uses_complete_sentences() -> None:
    """重叠上限落在数字或英文中间时，复用完整句，并避开排版折行。"""
    text = "甲" * 170 + "。服务 50+ 名员工。" + "SOP " + "乙" * 36 + "。按工作空间权限和\nAgent " + "丙" * 92 + "。"
    chunks = parse_knowledge_document("report.txt", text.encode(), max_chunk_characters=256,
                                      long_span_overlap_characters=47)
    assert len(chunks) == 2
    assert chunks[0].text.endswith("乙。")
    assert chunks[1].text == text[text.index("SOP"):]
    assert chunks[0].text + chunks[1].text.split("。", 1)[1] == text


def test_skip_partial_overlap() -> None:
    """最后一句超出重叠预算时，宁可不重复也不从句中开始。"""
    text = "甲" * 202 + "。安全要求" + "乙" * 100 + "。"
    chunks = parse_knowledge_document("report.txt", text.encode(), max_chunk_characters=256)
    assert [c.text for c in chunks] == [text[:203], text[203:]]


def test_pdf_confirmed_running_margins() -> None:
    """仅标题与带真实页码的页脚互证才去除，保留同页正文及来源。"""
    content = _pdf(b"BT /F1 12 Tf 50 250 Td (Annual Plan) Tj 0 -20 Td (Body one) Tj "
                   b"0 -20 Td (Annual / Plan 01 / 03) Tj ET",
                   b"BT /F1 12 Tf 50 250 Td (Annual Plan) Tj 0 -20 Td (Body two) Tj "
                   b"0 -20 Td (Annual / Plan 02 / 03) Tj ET",
                   b"BT /F1 12 Tf 50 250 Td (Annual Plan) Tj 0 -20 Td (Body three) Tj "
                   b"0 -20 Td (Other Plan 03 / 03) Tj ET")
    first, second, third = parse_knowledge_document("report.pdf", content)
    assert first.text == "Annual Plan\nBody one"
    assert second.text == "Body two"
    assert "Other Plan 03 / 03" in third.text
    assert first.positions == [{"kind": "pdf", "page": 1, "running_header": "Annual Plan",
                                "running_footer": "Annual / Plan 01 / 03"}]


def test_resume_projects_follow_page_coordinates() -> None:
    """标题先写入 PDF 时，正文不能全部落入最后一个项目。"""
    pdf = _pdf(b"BT /F1 12 Tf 20 275 Td (Projects) Tj 0 -25 Td (Alpha 2021-2022) Tj "
               b"0 -75 Td (Beta 2022-2023) Tj 0 -75 Td (Education) Tj "
               b"0 -20 Td (University 2017-2021) Tj ET "
               b"BT /F1 12 Tf 20 225 Td (First work.) Tj 0 -75 Td (Second work.) Tj ET")
    chunks = parse_knowledge_document("resume.pdf", pdf, structured=True)
    assert len(chunks) == 3
    assert "First work." in chunks[0].text and "Second work." not in chunks[0].text
    assert "Second work." in chunks[1].text and "Alpha" not in chunks[1].text
    assert "University" in chunks[2].text
    assert [c.positions[0]["parent_id"] for c in chunks] == [1, 2, 3]  # type: ignore[index]


def test_resume_fallback_for_parallel_columns() -> None:
    """左右栏同一基线上的正文不能按纵坐标误挂到同一个项目下。"""
    pdf = _pdf(b"BT /F1 12 Tf 20 275 Td (Projects) Tj 0 -25 Td (Alpha 2021-2022) Tj "
               b"0 -75 Td (Education) Tj 0 -25 Td (University 2017-2021) Tj ET "
               b"BT /F1 12 Tf 175 225 Td (Side column.) Tj ET")
    chunks = parse_knowledge_document("resume.pdf", pdf, structured=True)
    assert len(chunks) == 1
    assert "Side column." in chunks[0].text
    position = chunks[0].positions[0]
    assert isinstance(position, dict) and "section" not in position


def test_resume_continuation_keeps_project_title() -> None:
    """长项目按条目切分后，每个子块仍能单独识别所属项目。"""
    pdf = _pdf(b"BT /F1 12 Tf 20 275 Td (Projects) Tj 0 -25 Td (Alpha 2021-2022) Tj "
               b"0 -25 Td (" + b"A" * 150 + b".) Tj 0 -25 Td (" + b"B" * 150 + b".) Tj "
               b"0 -25 Td (Education) Tj 0 -25 Td (University 2017-2021) Tj ET")
    chunks = parse_knowledge_document("resume.pdf", pdf, structured=True, max_chunk_characters=256)
    assert len(chunks) == 3
    assert all(c.text.startswith("Projects / Alpha") and len(c.text) <= 256 for c in chunks[:2])
    assert chunks[0].positions == chunks[1].positions


@pytest.mark.parametrize(("mode", "enabled", "calls"), [("deep", True, 1), ("deep", False, 0), ("basic", True, 0)])
def test_full_page_opt_in(monkeypatch: pytest.MonkeyPatch, mode: str, enabled: bool, calls: int) -> None:
    """纯文字页必须同时选择深度模式和整页复核，原文不得被模型替换。"""
    from app.services.knowledge_strategy import ChunkOptions

    sent = []
    runtime = _runtime()
    runtime.policy = ImagePolicy.model_validate({"mode": mode})

    def understand(*args: object) -> Transcription:
        """独立记录实际进入视觉适配器的页数。"""
        sent.append(args[0])
        return Transcription(text="Normal heading\nExtra label")

    monkeypatch.setattr(knowledge_parsing, "_ocr_pdf_page", lambda *_: "Normal heading")
    monkeypatch.setattr(knowledge_parsing, "_render_pdf_page", lambda _, source, *args: source.parent / "page.png")
    monkeypatch.setattr(knowledge_parsing, "understand", understand)
    chunks = parse_knowledge_document(
        "文字.pdf", _pdf(b"BT /F1 12 Tf 30 250 Td (Normal heading) Tj ET"),
        tesseract_command="ocr", pdftoppm_command="render",
        image_runtime=runtime, chunk_options=ChunkOptions(page_vision=enabled),
    )
    assert len(sent) == calls
    assert [c.text for c in chunks] == ["Normal heading"] + ["Extra label"] * calls


def test_native_inset_ocr(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """小图 OCR 和原图预览共享同一裁剪框，不能整页重读。"""
    commands = knowledge_parsing._OcrCommands("render", "ocr", "eng", small=(.1, .2, .3, .6))
    source = tmp_path / "page.png"
    Image.new("RGB", (1000, 500)).save(source)

    def recognize(_: object, image: Path, *args: object) -> str:
        """验证真实传给 OCR 的图像尺寸。"""
        with Image.open(image) as crop:
            assert crop.size == (200, 200)
        return "小图标签"

    monkeypatch.setattr(knowledge_parsing, "_render_pdf_page", lambda *_: source)
    monkeypatch.setattr(knowledge_parsing, "_recognize_image", recognize)
    assert knowledge_parsing._ocr_pdf_page(commands, source, 1, 10) == "小图标签"
    assert commands.metrics["insets"] == 1


def test_full_page_repeat_preserves_local_labels(monkeypatch: pytest.MonkeyPatch) -> None:
    """模型只返回文字层时，仍须保留本地识别的图注。"""
    from app.services.knowledge_strategy import ChunkOptions

    monkeypatch.setattr(knowledge_parsing, "_ocr_pdf_page", lambda *_: "Title\nChart label")
    monkeypatch.setattr(knowledge_parsing, "_render_pdf_page", lambda _, source, *args: source.parent / "page.png")
    monkeypatch.setattr(knowledge_parsing, "understand", lambda *_: Transcription(text="Title"))
    chunks = parse_knowledge_document(
        "图文.pdf", _pdf(b"BT /F1 12 Tf 30 250 Td (Title) Tj ET"), tesseract_command="ocr",
        pdftoppm_command="render", image_runtime=_runtime(), chunk_options=ChunkOptions(page_vision=True),
    )
    assert [c.text for c in chunks] == ["Title", "Chart label"]
    assert "visual_model" not in chunks[1].positions[0]
