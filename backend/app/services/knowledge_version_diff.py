"""基于已授权原件的有界版本比较。"""

import asyncio
from collections.abc import Generator, Iterator
from difflib import unified_diff
from itertools import islice
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from app.core.errors import ApplicationError
from app.schemas.knowledge import KnowledgeVersionDiff
from app.services.knowledge_objects import KnowledgeObjectError, KnowledgeObjectRead
from app.services.knowledge_parsing import (
    KnowledgeParsingError,
    docx_comparison_lines,
    parse_knowledge_document,
    text_comparison_lines,
    xlsx_comparison_lines,
)

if TYPE_CHECKING:
    from app.schemas.auth import ResourceScope
    from app.services.knowledge import KnowledgeService

_MAX_FILE_BYTES = 64 * 1024 * 1024
_MAX_INPUT_LINES = 2_000
_MAX_INPUT_CHARS = 60_000
_MAX_OUTPUT_LINES = 800
_TEXT_FORMATS = {".txt", ".md", ".markdown", ".csv"}
_EXTRACT_FORMATS = {".pdf", ".pptx", ".html", ".htm", ".eml"}
type TextSource = Literal["original_text", "original_structure", "spreadsheet_structure", "extracted_text"]


async def _read_original(service: "KnowledgeService", scope: "ResourceScope", document_id: UUID) -> tuple[str, bytes]:
    """重新检查此端原件的授权并有界读取，返回文件名及原始字节。"""
    download = await service.open_document_file(scope, document_id)
    file = download.file
    limit = min(service.settings.knowledge_max_file_bytes, _MAX_FILE_BYTES)
    data = bytearray()
    try:
        if file.content_length is not None and file.content_length > limit:
            raise ApplicationError("DOCUMENT_VERSION_DIFF_TOO_LARGE", "原件超过在线比较上限，请并排核对原件", 413)
        async for block in file.stream():
            if len(data) + len(block) > limit:
                raise ApplicationError("DOCUMENT_VERSION_DIFF_TOO_LARGE", "原件超过在线比较上限，请并排核对原件", 413)
            data.extend(block)
    except KnowledgeObjectError as exc:
        raise ApplicationError("KNOWLEDGE_OBJECT_UNAVAILABLE", "暂时无法读取比较原件", 502) from exc
    finally:
        if isinstance(file, KnowledgeObjectRead):
            await file.close()
        else:
            await file.aclose()
    return download.view.name, bytes(data)


def _extract(filename: str, content: bytes) -> tuple[Iterator[str], TextSource]:
    """按文件类型选择原件比较的正文来源。"""
    extension = PurePosixPath(filename).suffix.lower()
    if extension in _TEXT_FORMATS:
        return text_comparison_lines(content), "original_text"
    if extension == ".docx":
        return docx_comparison_lines(content), "original_structure"
    if extension == ".xlsx":
        return xlsx_comparison_lines(content), "spreadsheet_structure"
    if extension not in _EXTRACT_FORMATS:
        raise KnowledgeParsingError("此格式适合并排检查原件")
    parsed = parse_knowledge_document(filename, content)
    return (line for chunk in parsed for line in chunk.text.splitlines()), "extracted_text"


def _bounded(lines: Iterator[str]) -> tuple[list[str], bool]:
    """限制比较规模，明确标记未读取的正文。"""
    collected: list[str] = []
    length = 0
    try:
        for line in lines:
            length += len(line) + 1
            if length > _MAX_INPUT_CHARS or len(collected) == _MAX_INPUT_LINES:
                return collected, True
            collected.append(line)
    finally:
        if isinstance(lines, Generator):
            lines.close()
    return collected, False


def compare_originals(old_name: str, old_data: bytes, new_name: str, new_data: bytes) -> KnowledgeVersionDiff:
    """比较完全相同的字节或提取后的稳定原文。

    Args:
        old_name: 基线文件名。
        old_data: 基线原件。
        new_name: 候选文件名。
        new_data: 候选原件。

    Returns:
        带内容来源及覆盖说明的差异结果。
    """
    if old_data == new_data:
        return KnowledgeVersionDiff(lines=[], truncated=False, source="identical", coverage="两份原件字节相同。")
    try:
        old_lines, old_source = _extract(old_name, old_data)
        new_lines, new_source = _extract(new_name, new_data)
        before, old_partial = _bounded(old_lines)
        after, new_partial = _bounded(new_lines)
    except (KnowledgeParsingError, UnicodeError):
        return KnowledgeVersionDiff(
            lines=[], truncated=True, source="visual_only", coverage="正文无法可靠提取，请并排核对两份原件。",
        )
    source: TextSource = old_source if old_source == new_source else "extracted_text"
    coverage = {
        "original_text": "比较两份原文的文本行。换行编码和文件编码差异请核对原件。",
        "original_structure": "比较 Word 正文段落与表格内容。版式、图片、签章和页眉页脚请核对原件。",
        "spreadsheet_structure": (
            "比较工作表顺序、合并范围、单元格值和公式。"
            "行列插入按坐标显示影响，公式重算结果、样式和图表请核对原件。"
        ),
        "extracted_text": "比较可提取的正文。图像、版式和无法提取的内容请核对原件。",
    }[source]
    diff = list(islice(unified_diff(before, after, lineterm=""), _MAX_OUTPUT_LINES + 1))
    return KnowledgeVersionDiff(
        lines=diff[:_MAX_OUTPUT_LINES],
        truncated=old_partial or new_partial or len(diff) > _MAX_OUTPUT_LINES,
        source=source,
        coverage=coverage,
    )


async def compare_document_versions(
    service: "KnowledgeService", scope: "ResourceScope", before_id: UUID, after_id: UUID,
) -> KnowledgeVersionDiff:
    """在服务层完成同链校验后，打开两份原件并在工作线程比较。"""
    old_name, old_data = await _read_original(service, scope, before_id)
    new_name, new_data = await _read_original(service, scope, after_id)
    return await asyncio.to_thread(compare_originals, old_name, old_data, new_name, new_data)
