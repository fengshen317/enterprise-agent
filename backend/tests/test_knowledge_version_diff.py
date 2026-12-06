"""比较功能直接读原件，覆盖文控评审容易误判的几种格式。"""

from io import BytesIO
from zipfile import ZipFile

from app.services.knowledge_version_diff import compare_originals


def _docx(quantity: str, image: bytes = b"") -> bytes:
    """创建保留原始 Word XML 的最小比较样本。"""
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body><w:p><w:r><w:t>来料检验规范</w:t></w:r></w:p>'
            f'<w:tbl><w:tr><w:tc><w:p><w:r><w:t>{quantity}</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>件</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
            '</w:body></w:document>',
        )
        if image:
            archive.writestr("word/media/image1.png", image)
    return buffer.getvalue()


def test_original_docx_diff_reports_table_change() -> None:
    """对比单元格原文，避免把切块结果当作 Word 变更。"""
    result = compare_originals("sop.docx", _docx("5"), "sop.docx", _docx("8"))

    assert result.source == "original_structure"
    assert '-表格行 ["5", "件"]' in result.lines
    assert '+表格行 ["8", "件"]' in result.lines
    assert not result.truncated


def test_identical_file_and_uncovered_image_have_distinct_results() -> None:
    """图片变化只提示人工对照，字节相同可以明确确认。"""
    before = _docx("5", b"first")
    identical = compare_originals("sop.docx", before, "sop.docx", before)
    changed = compare_originals("sop.docx", before, "sop.docx", _docx("5", b"second"))

    assert identical.source == "identical"
    assert changed.source == "original_structure"
    assert changed.lines == []
    assert "图片" in changed.coverage


def test_text_preserves_indentation_and_bounds_output() -> None:
    """文本逐行比较保留缩进，超出范围的内容有明确标记。"""
    old = "  数量 5\n\n" + "保持\n" * 3_000
    new = "    数量 8\n\n" + "保持\n" * 3_000
    result = compare_originals("sop.md", old.encode(), "sop.md", new.encode())

    assert result.source == "original_text"
    assert "-  数量 5" in result.lines
    assert "+    数量 8" in result.lines
    assert result.truncated


def test_unreadable_original_reports_visual_comparison() -> None:
    """一端无法提取时仍能提示查看原件。"""
    result = compare_originals("sop.docx", b"invalid zip", "sop.docx", _docx("5"))

    assert result.source == "visual_only"
    assert result.truncated
    assert result.lines == []
