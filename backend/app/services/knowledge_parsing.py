"""从知识库原件提取可定位的文本片段。"""

import csv
import hashlib
import json
import re
import subprocess
from collections.abc import Generator, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack
from contextvars import ContextVar
from dataclasses import dataclass, field
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from html.parser import HTMLParser
from io import BytesIO, StringIO
from os import environ
from pathlib import Path, PurePath
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Final, cast
from unicodedata import normalize
from urllib.parse import unquote, urljoin
from xml.etree.ElementTree import Element, ParseError
from zipfile import BadZipFile, ZipFile

from defusedxml.common import DefusedXmlException  # type: ignore[import-untyped]
from defusedxml.ElementTree import fromstring, iterparse  # type: ignore[import-untyped]
from openpyxl import load_workbook  # type: ignore[import-untyped]
from openpyxl.utils.cell import coordinate_to_tuple, get_column_letter, range_boundaries  # type: ignore[import-untyped]
from openpyxl.utils.exceptions import InvalidFileException  # type: ignore[import-untyped]
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula  # type: ignore[import-untyped]
from PIL import Image, UnidentifiedImageError
from pypdf import PdfReader, apply_configuration
from pypdf.errors import PyPdfError

from app.schemas.knowledge import KnowledgeChunkStrategy
from app.services.image_understanding import ImageRuntime, Transcription, review_reason, understand
from app.services.knowledge_panels import panel_count, read_panel
from app.services.knowledge_visual import VisualPage, VisualParsingError, recognize_visual_page
from app.services.model_discovery import image_generator

_MIB = 1024 * 1024
_MAX_INPUT_BYTES = 64 * _MIB
_MAX_OFFICE_BYTES = 64 * _MIB
_MAX_OFFICE_ENTRIES = 4096
_MAX_PDF_PAGES = 1000
_MAX_OCR_PAGES = 20
_MAX_MIXED_OCR_PAGES = 40
_MAX_WORD_OCR_IMAGES = 150
_MAX_VISUAL_FAILURES = 2
_SMART_VISUAL_SECONDS = 90
_MAX_OCR_IMAGE_PIXELS = 24_000_000
_OCR_MAX_PX = 2400
_OCR_RENDER_SECONDS = 15
_OCR_RECOGNITION_SECONDS = 25
_OCR_DOCUMENT_SECONDS = 150
_MAX_OCR_TEXT_BYTES = _MIB
_MAX_SLIDES = 1000
_MAX_SHEETS = 100
_MAX_ROWS = 100_000
_MAX_COLUMNS = 256
_MAX_MERGED_CELLS = 100_000
_MAX_CHUNKS = 10_000
_CHUNK_CHARS = 512
_OVERLAP_CHARS = 64
_MAX_CONTEXT_CHARS = 128
_CHUNK_STRATEGY_ID = "native-structure-v1"
_chunk_characters: ContextVar[int] = ContextVar("knowledge_chunk_characters", default=_CHUNK_CHARS)
_overlap_characters: ContextVar[int] = ContextVar("knowledge_overlap_characters", default=_OVERLAP_CHARS)
_CHUNK_RULES = {
    "pdf": "按原件物理页切分。扫描页和带图页面的补充 OCR 单独记录，保留原件页码。",
    "doc": "从原件生成 DOCX 临时副本，按章节、段落和表格行切分。插图 OCR 单独成块，位置以副本为准。",
    "xls": "从原件生成 XLSX 临时副本，按工作表和相邻有效行切分，保留副本中的工作表名称和行列范围。",
    "ppt": "从原件生成 PPTX 临时副本，按幻灯片切分，保留副本中的幻灯片序号。",
    "docx": "按章节、正文段落和表格行切分。插图 OCR 单独成块，保留原件段落或表格行位置。",
    "xlsx": "按工作表切分，在同一工作表内合并相邻有效行，并保留工作表名称和实际行列范围。",
    "csv": "按实际行切分并合并相邻有效行，保留行列范围。",
    "pptx": "按单张幻灯片切分，在同一张幻灯片内合并邻近文本或表格内容。",
    "markdown": "按 Markdown 标题组织章节，在章节内合并相邻正文单元并保留原件行号。",
    "txt": "按段落合并相邻正文单元，保留原件行号。",
    "html": "提取可读正文，在正文内合并相邻段落。",
    "eml": "保留邮件主题和主正文，在正文内合并相邻段落。",
}
_WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_SHEET_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_PRESENTATION_NS = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_DRAWING_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_PICTURE_NS = "{http://schemas.openxmlformats.org/drawingml/2006/picture}"
_REL_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_REL_EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
_VML_IMAGE = "{urn:schemas-microsoft-com:vml}imagedata"
_WORD_RASTER_TYPES = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp"}
_MD_HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+|$)(.*)$")
_MD_UNDERLINE = re.compile(r"^ {0,3}(=+|-+)\s*$")
_MD_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_WORD_HEADING = re.compile(r"(?:heading\s*|标题\s*)([1-9])", re.IGNORECASE)
_BREAK_CHARS = frozenset("\n\t 。！？；，.!?;")
_OCR_CJK_SPACES = re.compile(r"(?<=[\u3400-\u9fff\uf900-\ufaff])[ \t]+(?=[\u3400-\u9fff\uf900-\ufaff])")
_PDF_PAGE_LABEL = re.compile(r"(?:(?:page|第)\s*)?\d+(?:\s*(?:页|/\s*\d+|of\s*\d+))?", re.IGNORECASE)
_GRAPHIC_OPERATORS = {b"Do", b"INLINE IMAGE"}
_PAINT_OPERATORS = {b"Do", b"INLINE IMAGE", b"sh", b"S", b"s", b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*"}
_MISSING_FORMULA_VALUE: Final = "[公式缺少缓存值]"


class KnowledgeParsingError(ValueError):
    """原件保存成功但文本覆盖不足，索引任务应记录可诊断的失败。"""


@dataclass(frozen=True)
class ParsedKnowledgeChunk:
    """一段待向量化的正文，以及可序列化的原件位置。"""

    text: str
    positions: list[object]


def structure_chunks(chunks: list[ParsedKnowledgeChunk], parent_limit: int = 1500) -> list[ParsedKnowledgeChunk]:
    """在同一索引批次内用连续子块表示父块，不重复写入或向量化父正文。"""
    result: list[ParsedKnowledgeChunk] = []
    previous: tuple[object, ...] = ()
    parent = size = 0
    for item in chunks:
        first = item.positions[0] if item.positions else {}
        pos = first if isinstance(first, dict) else {}
        key = (pos.get("page"), pos.get("panel"), pos.get("section"))
        if previous != key or size + len(item.text) > parent_limit:
            parent += 1
            size = 0
        previous = key
        size += len(item.text)
        result.append(ParsedKnowledgeChunk(item.text, [
            {**entry, "parent_id": parent} if isinstance(entry, dict) else entry for entry in item.positions
        ]))
    return result


@dataclass(frozen=True)
class _Span:
    """保留自然边界和原件中的闭区间。"""

    first: int
    last: int
    text: str
    last_column: int = 0


@dataclass
class _OcrCommands:
    """由部署方传入受信任的本机程序路径和识别语言。"""

    rasterizer: str
    recognizer: str
    language: str
    runtime: ImageRuntime | None = None
    failures: dict[tuple[str, str], int] = field(default_factory=dict)
    fallback: set[str] = field(default_factory=set)
    visual_seconds: float = 0.0

    @property
    def allowance(self) -> float:
        """视觉等待只补偿一次，不得无限延长本地识别时限。"""
        return min(self.visual_seconds, _SMART_VISUAL_SECONDS)


def _review_image(
    commands: _OcrCommands, image: Path, text: str, mixed: bool, deadline: float, context: str = "",
) -> tuple[Transcription, str]:
    """服务失败时保留已有 OCR，避免空转录覆盖可检索的原文。"""
    runtime = commands.runtime
    if runtime and (model := runtime.choose(text, mixed, context)):
        if image_generator(model.model) and runtime.policy.mode == "deep":
            raise KnowledgeParsingError("当前配置为绘图模型，请改选支持图片输入和文本输出的模型，或仅本次使用基础解析")
        # 失败计数仅在本次文档中有效，避免同一不可用服务耗尽整份文档的 OCR 时间。
        key = (model.url, model.model)
        if commands.failures.get(key, 0) >= _MAX_VISUAL_FAILURES:
            return Transcription(text=""), ""
        strict = runtime.policy.mode == "deep"
        started = monotonic()
        if not strict:
            remaining = _SMART_VISUAL_SECONDS - commands.visual_seconds
            if remaining <= 0:
                commands.fallback.add("budget")
                return Transcription(text=""), ""
            deadline = min(started + remaining, deadline + remaining)
        try:
            result = understand(image, runtime.policy, model, deadline)
            if result.text.strip() or result.description.strip():
                commands.failures.pop(key, None)
                return result, model.model
            raise VisualParsingError("图文模型返回空内容")
        except VisualParsingError as exc:
            if runtime.policy.mode == "deep":
                raise KnowledgeParsingError("深度解析失败，请检查图文模型连接或返回格式") from exc
            commands.failures[key] = commands.failures.get(key, 0) + 1
            commands.fallback.add("vision")
        finally:
            if not strict:
                commands.visual_seconds += monotonic() - started
    return Transcription(text=""), ""


def _descriptions(result: Transcription, location: Mapping[str, object], name: str) -> Iterator[ParsedKnowledgeChunk]:
    """模型解读使用独立片段与来源，不冒充原文。"""
    if result.description.strip():
        yield from _pack_spans(_prose_spans(result.description.splitlines()),
                               {**location, "generated": True, "visual_model": name}, context="模型生成的图表描述")


def _run_ocr_program(argv: list[str], label: str, deadline: float, limit: int) -> None:
    """限制每次识别程序的运行时间和线程数。"""
    timeout = min(limit, deadline - monotonic())
    if timeout <= 0:
        raise KnowledgeParsingError(f"{label}识别前已超过文档 OCR 总时限")
    try:
        subprocess.run(argv, check=True, timeout=timeout, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, env={**environ, "OMP_THREAD_LIMIT": "1"})
    except subprocess.TimeoutExpired as exc:
        raise KnowledgeParsingError(f"{label} OCR 超时") from exc
    except (OSError, subprocess.CalledProcessError) as exc:
        raise KnowledgeParsingError(f"{label} OCR 失败，请检查本机识别程序及语言包") from exc


def _recognize_image(commands: _OcrCommands, image: Path, label: str, deadline: float) -> str:
    """读取识别器写出的有限文本，保留图片没有文字这一正常结果。"""
    prefix = image.with_suffix("")
    result = image.with_suffix(".txt")
    try:
        _run_ocr_program([commands.recognizer, str(image), str(prefix), "-l", commands.language],
                         label, deadline, _OCR_RECOGNITION_SECONDS)
        if result.stat().st_size > _MAX_OCR_TEXT_BYTES:
            raise KnowledgeParsingError(f"{label} OCR 输出超过文本限额")
        text = result.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as exc:
        raise KnowledgeParsingError(f"{label} OCR 结果无法读取") from exc
    finally:
        result.unlink(missing_ok=True)
    return _OCR_CJK_SPACES.sub("", text)


def native_chunk_strategy(
    filename: str, max_chunk_characters: int = _CHUNK_CHARS, long_span_overlap_characters: int = _OVERLAP_CHARS,
    *, parent_characters: int | None = None,
) -> KnowledgeChunkStrategy:
    """从文件格式和解析器常量生成当前策略说明。"""
    suffix = PurePath(filename).suffix.removeprefix(".").lower()
    format_name = {"md": "markdown", "htm": "html"}.get(suffix, suffix or "unknown")
    hierarchical = parent_characters is not None and format_name in {"pdf", "doc", "docx"}
    description = _CHUNK_RULES.get(format_name, "当前原生解析器暂未为此格式定义分块规则。")
    if hierarchical:
        description += f" 按章节或版面组织父块，目标上限 {parent_characters} 字符。检索命中子块后补充父块上下文。"
    return KnowledgeChunkStrategy(
        id="native-parent-child-v1" if hierarchical else _CHUNK_STRATEGY_ID,
        format=format_name,
        description=description,
        max_chunk_characters=max_chunk_characters,
        long_span_overlap_characters=long_span_overlap_characters,
        max_context_characters=_MAX_CONTEXT_CHARS,
    )


def _decode_text(content: bytes) -> str:
    """优先识别 BOM 和 UTF-8，兼容中文 Windows 导出的 GB18030。"""
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-32" if content.startswith(b"\xff\xfe\x00\x00") else "utf-16"
        decoded = content.decode(encoding)
    elif content.startswith(b"\x00\x00\xfe\xff"):
        decoded = content.decode("utf-32")
    else:
        try:
            decoded = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            decoded = content.decode("gb18030")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", decoded):
        raise KnowledgeParsingError("文件包含无法作为文本读取的控制字符")
    return decoded


def _split_long_text(text: str, limit: int) -> Iterator[str]:
    """仅切分超长单元，优先换行或标点，避免丢失边界上下文。"""
    offset = 0
    while len(text) - offset > limit:
        end = offset + limit
        for boundary in range(end - 1, offset + limit // 2, -1):
            if text[boundary] in _BREAK_CHARS:
                end = boundary + 1
                break
        yield text[offset:end].strip()
        offset = end - min(_overlap_characters.get(), limit // 2)
    if remainder := text[offset:].strip():
        yield remainder


def _pack_spans(
    spans: Iterable[_Span],
    location: Mapping[str, object],
    *,
    range_key: str = "",
    context: str = "",
) -> Iterator[ParsedKnowledgeChunk]:
    """合并相邻小单元，保持章节、页面与非连续表格行的边界。"""
    prefix = f"{context[:_MAX_CONTEXT_CHARS]}\n" if context else ""
    limit = _chunk_characters.get() - len(prefix)
    pieces: list[str] = []
    size = first = last = last_column = 0

    def chunk(body: str, start: int, end: int, column_end: int) -> ParsedKnowledgeChunk:
        """按闭区间生成独立的位置对象，供引用及原件导航使用。"""
        position = dict(location)
        if range_key:
            position.update({f"{range_key}_start": start, f"{range_key}_end": end})
        if column_end:
            position.update({"column_start": 1, "column_end": column_end})
        return ParsedKnowledgeChunk(body if prefix and (body == prefix.strip() or body.startswith(prefix))
                                    else prefix + body, [position])

    for span in spans:
        body = span.text.strip()
        if not body:
            continue
        if pieces and (size + len(body) + 1 > limit or (range_key == "row" and span.first > last + 1)):
            yield chunk("\n".join(pieces), first, last, last_column)
            pieces.clear()
            size = last_column = 0
        if len(body) > limit:
            for part in _split_long_text(body, limit):
                if part:
                    yield chunk(part, span.first, span.last, span.last_column)
            continue
        if not pieces:
            first = span.first
        else:
            size += 1
        pieces.append(body)
        size += len(body)
        last = span.last
        last_column = max(last_column, span.last_column)
    if pieces:
        yield chunk("\n".join(pieces), first, last, last_column)


def _section_path(headings: list[tuple[int, str]], level: int, title: str) -> str:
    """只保留当前标题祖先，使同名小节可按完整路径区分。"""
    while headings and headings[-1][0] >= level:
        headings.pop()
    if title:
        headings.append((level, title))
    return " / ".join(heading for _, heading in headings)


def _prose_spans(lines: Sequence[str]) -> Iterator[_Span]:
    """按空行分段并保留原行号，即使中间有空白行也不重排编号。"""
    start = 0
    for index, line in enumerate(lines, 1):
        if line.strip():
            start = start or index
        elif start:
            yield _Span(start, index - 1, "\n".join(lines[start - 1 : index - 1]))
            start = 0
    if start:
        yield _Span(start, len(lines), "\n".join(lines[start - 1 :]))


def _text_chunks(text: str, *, markdown: bool = False) -> Iterator[ParsedKnowledgeChunk]:
    """保留文本段落，Markdown 标题提供章节上下文和原始行号。"""
    base: dict[str, object] = {"kind": "text"}
    lines = text.splitlines()
    if not markdown:
        yield from _pack_spans(_prose_spans(lines), base, range_key="line")
        return
    headings: list[tuple[int, str]] = []
    section = fence = ""
    offset = 0
    for index, line in enumerate(lines):
        marker = _MD_FENCE.match(line)
        if marker:
            token = marker[1]
            if not fence:
                fence = token
            elif token.startswith(fence) and not line[marker.end() :].strip():
                fence = ""
            continue
        if fence:
            continue
        heading = _MD_HEADING.match(line)
        underline = _MD_UNDERLINE.fullmatch(lines[index + 1]) if index + 1 < len(lines) else None
        if heading:
            level = len(heading[1])
            title = re.sub(r"(?:^|[ \t]+)#+[ \t]*$", "", heading[2]).strip()
        elif underline and line.strip() and not _MD_UNDERLINE.fullmatch(line):
            level, title = (1 if underline[1][0] == "=" else 2), line.strip()
        else:
            continue
        yield from _markdown_section(lines, offset, index, base, section)
        offset = index
        section = _section_path(headings, level, title)
    yield from _markdown_section(lines, offset, len(lines), base, section)


def _markdown_section(
    lines: Sequence[str], start: int, end: int, base: dict[str, object], section: str,
) -> Iterator[ParsedKnowledgeChunk]:
    """将小节内行号换算成文件行号，保留标题原文。"""
    spans = (_Span(span.first + start, span.last + start, span.text) for span in _prose_spans(lines[start:end]))
    context = f"章节：{section}" if section else ""
    location = {**base, **({"section": section} if section else {})}
    yield from _pack_spans(spans, location, range_key="line", context=context)


def _render_pdf_page(commands: _OcrCommands, source: Path, page: int, deadline: float) -> Path:
    """渲染可见页面，供普通 OCR 和视觉解析复用同一像素范围。"""
    prefix = source.parent / "page"
    image = prefix.with_suffix(".png")
    label = f"PDF 第 {page} 页"
    _run_ocr_program(
        [commands.rasterizer, "-f", str(page), "-l", str(page), "-scale-to", str(_OCR_MAX_PX),
         "-cropbox", "-singlefile", "-png", str(source), str(prefix)],
        label, deadline, _OCR_RENDER_SECONDS,
    )
    return image


def _numbered_heading(text: str) -> int | None:
    """仅接受短标题，避免将参数和长句误当成章节。"""
    if len(text) > 60 or re.search(r"[。；！？]$", text):
        return None
    match = re.match(r"^(第[一二三四五六七八九十百零〇\d]+([章节])|[一二三四五六七八九十]+、)", text)
    if match:
        return 2 if match[2] == "节" else 1
    number = re.match(r"^(\d{1,2}(?:\.\d{1,2}){0,4})[、.\s]+(?=[^\d\s])", text)
    return number[1].count(".") + 1 if number else None


def _pdf_sections(text: str, location: dict[str, object]) -> Iterator[ParsedKnowledgeChunk]:
    """在物理页内保留编号小节边界，原件仍可按页定位。"""
    stack: list[tuple[int, str]] = []
    section = ""
    pending: list[str] = []
    for line in text.splitlines():
        level = _numbered_heading(line.strip())
        if level:
            if pending:
                yield from _pack_spans(_prose_spans(pending), location, context=section)
                pending.clear()
            section = _section_path(stack, level, line.strip())
            location = {**location, "section": section}
        pending.append(line)
    if pending:
        yield from _pack_spans(_prose_spans(pending), location, context=section)


def _slide_chunks(
    commands: _OcrCommands, source: Path, page: int, deadline: float,
) -> list[ParsedKnowledgeChunk]:
    """仅对长扫描页启用版面恢复，任何空面板都退回整页处理。"""
    image = _render_pdf_page(commands, source, page, deadline)
    prefix = source.parent / "panel"

    def recognize(crop: Image.Image, mode: str) -> str:
        """共享原任务的超时与输出限制。"""
        path = prefix.with_suffix(".png")
        crop.save(path)
        tsv = mode == "tsv"
        args = [commands.recognizer, str(path), str(prefix), "-l", commands.language, "--psm", "11" if tsv else mode]
        if tsv:
            args.append("tsv")
        _run_ocr_program(args, f"PDF 第 {page} 页", deadline, _OCR_RECOGNITION_SECONDS)
        output = prefix.with_suffix(".tsv" if tsv else ".txt")
        if output.stat().st_size > _MAX_OCR_TEXT_BYTES:
            raise KnowledgeParsingError("版面识别结果超过文本限额")
        return _OCR_CJK_SPACES.sub("", output.read_text(encoding="utf-8"))

    chunks: list[ParsedKnowledgeChunk] = []
    with Image.open(image) as raster:
        count = panel_count(raster)
        if count == 1:
            return []
        for index in range(count):
            box = (0, round(index * raster.height / count), raster.width, round((index + 1) * raster.height / count))
            lines = [_OCR_CJK_SPACES.sub("", line) for line in read_panel(raster.crop(box), recognize) if line.strip()]
            if not lines:
                return []
            if len(lines) > 1 and lines[0].isdigit():
                lines[:2] = [" ".join(lines[:2])]
            if all(re.match(r"^\d+\s", line) for line in lines):
                title = "编号目录"
            else:
                title = lines[0][:_MAX_CONTEXT_CHARS]
            location = {"kind": "pdf", "page": page, "panel": index + 1, "section": title, "ocr": True,
                        "bbox": list(box), "image_width": raster.width, "image_height": raster.height,
                        "coordinate_system": "image_pixels"}
            for line in lines:
                chunks.extend(_pack_spans(_prose_spans([line]), location))
    return chunks


def _ocr_pdf_page(commands: _OcrCommands, source: Path, page: int, deadline: float) -> str:
    """渲染可见页面再识别，避免把未展示的图片资源编入索引。"""
    image = source.parent / "page.png"
    try:
        image = _render_pdf_page(commands, source, page, deadline)
        return _recognize_image(commands, image, f"PDF 第 {page} 页", deadline)
    finally:
        image.unlink(missing_ok=True)


def _visual_pdf_page(commands: _OcrCommands, source: Path, page: int, deadline: float, url: str) -> VisualPage:
    """把本次渲染页发送到隔离视觉服务，始终清理临时图像。"""
    image = source.parent / "page.png"
    try:
        image = _render_pdf_page(commands, source, page, deadline)
        return recognize_visual_page(image, url, deadline)
    finally:
        image.unlink(missing_ok=True)


def _visual_pdf_chunks(
    page: VisualPage, location: Mapping[str, object], original: str,
) -> Iterator[ParsedKnowledgeChunk]:
    """按逻辑区域和标题分块，保留每段文字的原图坐标。"""
    ignored = {"table_of_contents", "header", "footer", "header_image", "footer_image", "aside_text", "number",
               "image", "figure", "chart"}
    headings = {"doc_title", "paragraph_title", "section_header", "title"}
    pieces: list[str] = []
    positions: list[object] = []
    panel = 0
    section = ""
    size = 0

    def flush() -> ParsedKnowledgeChunk | None:
        """只提交同一标题和逻辑区域内的文字，避免目录混入正文。"""
        if not pieces:
            return None
        return ParsedKnowledgeChunk("\n".join(pieces), list(positions))

    for region in sorted(page.regions, key=lambda item: (item.panel, item.order)):
        if region.label in ignored:
            if current := flush():
                yield current
            pieces, positions, size = [], [], 0
            section = ""
            continue
        lines = _ocr_new_lines(region.text, original) if original else region.text.splitlines()
        body = "\n".join(line.strip() for line in lines if line.strip())
        if not body:
            continue
        heading = region.label in headings
        if pieces and (heading or panel != region.panel):
            if current := flush():
                yield current
            pieces, positions, size = [], [], 0
        if panel != region.panel:
            section = ""
        panel = region.panel
        if heading:
            section = body[:_MAX_CONTEXT_CHARS]
        position = {**location, "ocr": True, "ocr_source": "vision", "panel": region.panel,
                    "region": region.order, "bbox": list(region.bbox), "coordinate_system": "image_pixels",
                    "image_width": page.width, "image_height": page.height, "visual_model": page.model,
                    **({"confidence": region.confidence} if region.confidence is not None else {})}
        limit = _chunk_characters.get() - (len(section) + 1 if not heading and section else 0)
        for part in _split_long_text(body, limit):
            if pieces and size + len(part) + 1 > _chunk_characters.get():
                if current := flush():
                    yield current
                pieces, positions, size = [], [], 0
            if not pieces and not heading and section:
                pieces.append(section)
                size = len(section)
            pieces.append(part)
            size += len(part) + (1 if len(pieces) > 1 else 0)
            positions.append(position)
    if current := flush():
        yield current


def _ocr_new_lines(recognized: str, original: str) -> list[str]:
    """只补充文字层没有的 OCR 行，轻微的标点与空格差异视为相同。"""
    native = re.sub(r"[\W_]+", "", normalize("NFKC", original).casefold())
    added: set[str] = set()
    lines: list[str] = []
    for line in recognized.splitlines():
        key = re.sub(r"[\W_]+", "", normalize("NFKC", line).casefold())
        if key and key not in native and key not in added:
            added.add(key)
            lines.append(line)
    return lines


def _pdf_chunks(
    content: bytes, ocr: _OcrCommands | None, visual_service_url: str | None,
) -> Iterator[ParsedKnowledgeChunk]:
    """逐页提取文字，扫描页识别正文，图文混排页补充可见图片文字。"""
    if not content.startswith(b"%PDF-"):
        raise KnowledgeParsingError("文件内容与 PDF 格式不符")
    with ExitStack() as resources, apply_configuration(
        maximum_declared_stream_length=16 * _MIB,
        zlib_maximum_output_length=16 * _MIB,
        brotli_maximum_output_length=16 * _MIB,
        lzw_maximum_output_length=16 * _MIB,
        run_length_maximum_output_length=16 * _MIB,
        array_based_stream_maximum_output_length=16 * _MIB,
        stream_decoding_work_maximum_length=32 * _MIB,
        stream_parsing_work_maximum_count=200_000,
        page_tree_maximum_entries=5000,
        xform_maximum_invocations_per_extraction=100,
        jbig2dec_binary=None,
    ):
        reader = PdfReader(BytesIO(content), strict=True, xref_stream_maximum_entries=100_000)
        if reader.is_encrypted:
            raise KnowledgeParsingError("请解锁 PDF 后重新建立索引")
        if len(reader.pages) > _MAX_PDF_PAGES:
            raise KnowledgeParsingError(f"PDF 超过 {_MAX_PDF_PAGES} 页，请拆分后上传")
        uncovered: list[int] = []
        source: Path | None = None
        ocr_count = 0
        mixed_count = 0
        deadline = 0.0
        for number, page in enumerate(reader.pages, 1):
            text = page.extract_text().replace("\x00", "").strip()
            location: dict[str, object] = {"kind": "pdf", "page": number}
            scan = not text or _PDF_PAGE_LABEL.fullmatch(text) is not None
            needs_ocr = False
            if scan:
                # 扫描页可能只有页码属于文本层，不能把页码当成正文覆盖证据。
                stream = page.get_contents()
                operators = _GRAPHIC_OPERATORS if text else _PAINT_OPERATORS
                needs_ocr = stream is not None and any(operator in operators for _, operator in stream.operations)
                if needs_ocr and ocr is None:
                    uncovered.append(number)
                    continue
            elif ocr is not None:
                needs_ocr = bool(page.images)
            if not needs_ocr or ocr is None:
                yield from _pdf_sections(text, location)
                continue
            if scan:
                ocr_count += 1
                if ocr_count > _MAX_OCR_PAGES:
                    raise KnowledgeParsingError(f"PDF 需要 OCR 的扫描页超过 {_MAX_OCR_PAGES} 页，请拆分后上传")
            else:
                mixed_count += 1
                if mixed_count > _MAX_MIXED_OCR_PAGES:
                    raise KnowledgeParsingError(
                        f"PDF 需要补充 OCR 的图文页超过 {_MAX_MIXED_OCR_PAGES} 页，请拆分后上传",
                    )
            if source is None:
                directory = resources.enter_context(TemporaryDirectory(prefix="knowledge-ocr-"))
                source = Path(directory) / "document.pdf"
                source.write_bytes(content)
                deadline = monotonic() + _OCR_DOCUMENT_SECONDS
            visual_chunks: list[ParsedKnowledgeChunk] = []
            if visual_service_url:
                try:
                    visual_page = _visual_pdf_page(ocr, source, number, deadline, visual_service_url)
                    visual_chunks = list(_visual_pdf_chunks(visual_page, location, "" if scan else text))
                except VisualParsingError:
                    visual_chunks = []
            ratio = float(page.cropbox.height) / max(float(page.cropbox.width), 1)
            if (scan and not visual_chunks and 2 <= round(ratio * 16 / 9) <= 6
                    and abs(ratio * 16 / 9 - round(ratio * 16 / 9)) < 0.03):
                visual_chunks = _slide_chunks(ocr, source, number, deadline)
            recognized = ("\n".join(c.text for c in visual_chunks) if visual_chunks
                          else _ocr_pdf_page(ocr, source, number, deadline))
            supplement = location
            candidate = ocr.runtime and ocr.runtime.choose(recognized, not scan, text)
            if candidate and ocr.allowance >= _SMART_VISUAL_SECONDS:
                ocr.fallback.add("budget")
            elif candidate and ocr.runtime:
                image = _render_pdf_page(ocr, source, number, deadline)
                try:
                    spent = ocr.allowance
                    result, name = _review_image(ocr, image, recognized, not scan, deadline, text)
                    deadline += ocr.allowance - spent
                finally:
                    image.unlink(missing_ok=True)
                if name:
                    reason = "deep" if ocr.runtime.policy.mode == "deep" else review_reason(recognized, text)
                    supplement = {**location, "review_reason": reason}
                    yield from _descriptions(result, supplement, name)
                    if result.text.strip():
                        visual_chunks = []
                        recognized = result.text
                        supplement = {**supplement, "visual_model": name, "ocr_source": "vision"}
                    elif not recognized and scan:
                        continue
            if visual_chunks:
                if not scan:
                    yield from _pdf_sections(text, location)
                yield from visual_chunks
                continue
            if scan:
                if not recognized:
                    raise KnowledgeParsingError(f"PDF 第 {number} 页 OCR 未识别到正文")
                yield from _pdf_sections(recognized, {**supplement, "ocr": True})
            else:
                yield from _pdf_sections(text, location)
                yield from _pack_spans(
                    _prose_spans(_ocr_new_lines(recognized, text)), {"ocr_source": "image", **supplement, "ocr": True},
                )
        if uncovered:
            pages = "、".join(map(str, uncovered[:12]))
            omitted = f"等 {len(uncovered)} 页" if len(uncovered) > 12 else "页"
            raise KnowledgeParsingError(f"PDF 第 {pages} {omitted}未提取到正文，需要 OCR 或可提取文字的原件")


def _read_xml(archive: ZipFile, path: str) -> Element:
    """安全读取 ZIP 内的 XML，禁止实体展开及外部引用。"""
    return cast(Element, fromstring(archive.read(path)))


def _package_targets(archive: ZipFile, path: str) -> dict[str, str]:
    """按包内关系定位部件，忽略外部链接，保持原件标注的顺序。"""
    parent, _, name = path.rpartition("/")
    relationships = _read_xml(archive, f"{parent}/_rels/{name}.rels")
    return {
        link.attrib["Id"]: unquote(urljoin(f"/{path}", link.attrib["Target"])).lstrip("/")
        for link in relationships
        if link.get("TargetMode") != "External"
    }


def _word_text(paragraph: Element) -> str:
    """合并同段格式运行，保留制表符与段内换行。"""
    reserved = {_WORD_NS + "tab": "\t", _WORD_NS + "br": "\n", _WORD_NS + "cr": "\n"}
    return "".join(
        (node.text or "") if node.tag == _WORD_NS + "t" else reserved.get(node.tag, "")
        for node in paragraph.iter()
    ).strip()


def _heading_level(value: str) -> int | None:
    """识别 Word 内置以及常见本地化的标题样式。"""
    match = _WORD_HEADING.fullmatch(value.strip())
    return int(match[1]) if match else None


def _word_outline(properties: Element | None) -> int | None:
    """只接收 Word 定义的九级大纲，忽略正文大纲级别。"""
    if properties is None:
        return None
    outline = properties.find(_WORD_NS + "outlineLvl")
    value = outline.get(_WORD_NS + "val", "") if outline is not None else ""
    return int(value) + 1 if value in "012345678" and value else None


def _word_styles(archive: ZipFile) -> dict[str, int]:
    """读取样式名及样式的大纲层级，避免依赖显示字体推断标题。"""
    if "word/styles.xml" not in archive.namelist():
        return {}
    levels: dict[str, int] = {}
    inheritance: dict[str, str] = {}
    for style in _read_xml(archive, "word/styles.xml").findall(_WORD_NS + "style"):
        style_id = style.get(_WORD_NS + "styleId", "")
        name = style.find(_WORD_NS + "name")
        inherited = style.find(_WORD_NS + "basedOn")
        level = _word_outline(style.find(_WORD_NS + "pPr")) or _heading_level(style_id)
        if level is None and name is not None:
            level = _heading_level(name.get(_WORD_NS + "val", ""))
        if level is not None:
            levels[style_id] = level
        elif inherited is not None:
            inheritance[style_id] = inherited.get(_WORD_NS + "val", "")
    for style_id, parent in inheritance.items():
        seen = {style_id}
        while parent in inheritance and parent not in seen and parent not in levels:
            seen.add(parent)
            parent = inheritance[parent]
        if parent in levels:
            levels[style_id] = levels[parent]
    return levels


def _word_blocks(container: Element) -> Iterator[Element]:
    """读取正文顺序，穿过内容控件并让表格保留为一个结构单元。"""
    for child in container:
        if child.tag in {_WORD_NS + "p", _WORD_NS + "tbl"}:
            yield child
        elif child.tag in {_WORD_NS + "sdt", _WORD_NS + "sdtContent", _WORD_NS + "customXml"}:
            yield from _word_blocks(child)


def _word_table_rows(table: Element) -> Iterator[_Span]:
    """按物理表行记录单元格，避免把表格段落计作正文段落。"""
    for number, row in enumerate(table.findall(_WORD_NS + "tr"), 1):
        cells = [
            "\n".join(filter(None, map(_word_text, cell.iter(_WORD_NS + "p"))))
            for cell in row.findall(_WORD_NS + "tc")
        ]
        if any(cells):
            yield _Span(number, number, " | ".join(cells))


def _word_image_refs(block: Element) -> Iterator[tuple[str, tuple[int, ...]]]:
    """按原件顺序读取内嵌图片和 Word 保存的裁剪范围。"""
    for node in block.iter():
        if node.tag in {_PICTURE_NS + "blipFill", _DRAWING_NS + "blipFill"}:
            blip = node.find(_DRAWING_NS + "blip")
            reference = blip.get(_REL_EMBED) if blip is not None else None
            if reference:
                crop = node.find(_DRAWING_NS + "srcRect")
                yield reference, (
                    tuple(int(crop.get(side, "0")) for side in ("l", "t", "r", "b")) if crop is not None else ()
                )
        elif node.tag == _VML_IMAGE and (reference := node.get(_REL_ID)):
            # 旧式裁剪参数与 DrawingML 不同，按正文内的现代位图分支处理可见裁剪。
            if not any(name in node.attrib for name in ("cropleft", "croptop", "cropright", "cropbottom")):
                yield reference, ()


def _render_word_image(raw: bytes, crop: tuple[int, ...], output: Path, label: str) -> None:
    """从原件位图生成受限 OCR 输入，应用可见裁剪和透明背景。"""
    try:
        with Image.open(BytesIO(raw)) as image:
            width, height = image.size
            if width * height > _MAX_OCR_IMAGE_PIXELS:
                raise KnowledgeParsingError(f"{label}分辨率过大，请缩小图片后上传")
            if crop:
                left, top, right, bottom = (max(0, value) / 100_000 for value in crop)
                bounds = (round(width * left), round(height * top),
                          round(width * (1 - right)), round(height * (1 - bottom)))
                if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
                    return
                source = image.crop(bounds)
            else:
                source = image
            try:
                source.thumbnail((_OCR_MAX_PX, _OCR_MAX_PX))
                with source.convert("RGBA") as rgba, Image.new("RGB", rgba.size, "white") as canvas:
                    with rgba.getchannel("A") as alpha:
                        canvas.paste(rgba, mask=alpha)
                    canvas.save(output)
            finally:
                if source is not image:
                    source.close()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise KnowledgeParsingError(f"{label}无法读取，请检查内嵌图片") from exc


def _docx_chunks(archive: ZipFile, ocr: _OcrCommands | None = None) -> Iterator[ParsedKnowledgeChunk]:
    """按阅读顺序提取结构文本，并将插图内容归到所在段落或表格。"""
    with ExitStack() as resources:
        yield from _docx_body_chunks(archive, ocr, resources)


def _docx_body_chunks(
    archive: ZipFile, ocr: _OcrCommands | None, resources: ExitStack,
) -> Iterator[ParsedKnowledgeChunk]:
    """按原件顺序生成章节、正文段落和表格行，避免虚构 Word 页码。"""
    body = _read_xml(archive, "word/document.xml").find(_WORD_NS + "body")
    if body is None:
        raise KnowledgeParsingError("DOCX 缺少正文部件")
    styles = _word_styles(archive)
    headings: list[tuple[int, str]] = []
    section = ""
    pending: list[_Span] = []
    paragraph = table = 0
    targets: dict[str, str] | None = None
    image_cache: dict[tuple[str, tuple[int, ...]], str] = {}
    reviews: dict[tuple[str, tuple[int, ...]], tuple[Transcription, str]] = {}
    image_file: Path | None = None
    deadline = 0.0

    def paragraphs() -> Iterator[ParsedKnowledgeChunk]:
        """保留段落序号和小节定位，按阅读顺序输出表格前的正文。"""
        location = {"kind": "docx", **({"section": section} if section else {})}
        return _pack_spans(pending, location, range_key="paragraph", context=f"章节：{section}" if section else "")

    def images(block: Element, location: Mapping[str, object], label: str) -> Iterator[ParsedKnowledgeChunk]:
        """对相同位图及裁剪只识别一次，引用各自保留出现的位置。"""
        nonlocal targets, image_file, deadline
        if ocr is None:
            return
        references = dict.fromkeys(_word_image_refs(block))
        if not references:
            return
        if targets is None:
            targets = _package_targets(archive, "word/document.xml")
        for index, (reference, crop) in enumerate(references, 1):
            path = targets.get(reference, "")
            if not path or PurePath(path).suffix.lower() not in _WORD_RASTER_TYPES:
                continue
            raw = archive.read(path)
            key = (hashlib.sha256(raw).hexdigest(), crop)
            if key not in image_cache:
                if len(image_cache) >= _MAX_WORD_OCR_IMAGES:
                    raise KnowledgeParsingError(f"Word 需要识别的不同图片超过 {_MAX_WORD_OCR_IMAGES} 张，请拆分后上传")
                if image_file is None:
                    directory = resources.enter_context(TemporaryDirectory(prefix="knowledge-ocr-"))
                    image_file = Path(directory) / "word-image.png"
                    deadline = monotonic() + _OCR_DOCUMENT_SECONDS
                image_label = f"Word {label}的第 {index} 张图"
                _render_word_image(raw, crop, image_file, image_label)
                try:
                    image_cache[key] = (
                        _recognize_image(ocr, image_file, image_label, deadline) if image_file.exists() else ""
                    )
                    if ocr.runtime and image_file.exists():
                        spent = ocr.allowance
                        reviews[key] = _review_image(ocr, image_file, image_cache[key], True, deadline, section)
                        deadline += ocr.allowance - spent
                finally:
                    image_file.unlink(missing_ok=True)
            image_location = {**location, "ocr": True, "ocr_source": "image", "image": index}
            text = image_cache[key]
            if key in reviews:
                result, name = reviews[key]
                reason = "deep" if ocr.runtime and ocr.runtime.policy.mode == "deep" else review_reason(text, section)
                yield from _descriptions(result, {**location, "image": index, "review_reason": reason}, name)
                if name and result.text.strip():
                    image_location.update(visual_model=name, ocr_source="vision", review_reason=reason)
                    text = result.text
            if text:
                context = f"章节：{section}，图片文字" if section else "图片文字"
                yield from _pack_spans(
                    _prose_spans(text.splitlines()), image_location,
                    context=context,
                )

    for block in _word_blocks(body):
        if block.tag == _WORD_NS + "tbl":
            yield from paragraphs()
            pending.clear()
            table += 1
            location = {"kind": "docx", "table": table, **({"section": section} if section else {})}
            context = f"章节：{section}，表 {table}" if section else f"表 {table}"
            yield from _pack_spans(_word_table_rows(block), location, range_key="row", context=context)
            for row, item in enumerate(block.findall(_WORD_NS + "tr"), 1):
                yield from images(item, {**location, "row_start": row, "row_end": row}, f"表 {table} 第 {row} 行")
            continue
        paragraph += 1
        text = _word_text(block)
        if text:
            properties = block.find(_WORD_NS + "pPr")
            style = properties.find(_WORD_NS + "pStyle") if properties is not None else None
            style_id = style.get(_WORD_NS + "val", "") if style is not None else ""
            level = _word_outline(properties) or styles.get(style_id) or _heading_level(style_id)
            # 目录与正文的编号相同，将目录页码混入章节路径会导致重复父块。
            if re.fullmatch(r"(?:toc|目录)\s*[1-9]", style_id, re.IGNORECASE):
                level = None
            else:
                level = level or _numbered_heading(text.strip())
            if level:
                yield from paragraphs()
                pending.clear()
                section = _section_path(headings, level, text)
            pending.append(_Span(paragraph, paragraph, text))
        location = {"kind": "docx", "paragraph_start": paragraph, "paragraph_end": paragraph}
        if section:
            location["section"] = section
        recognized = images(block, location, f"第 {paragraph} 段")
        if first_image := next(recognized, None):
            yield from paragraphs()
            pending.clear()
            yield first_image
            yield from recognized
    yield from paragraphs()


def docx_comparison_lines(content: bytes) -> Iterator[str]:
    """从原件顺序提取段落和单元格，供版本比较复用。

    Args:
        content: 经过原件大小检查的 DOCX 字节。

    Yields:
        可直接比较的正文行及表格边界。
    """
    try:
        with ZipFile(BytesIO(content)) as archive:
            entries = archive.infolist()
            if len(entries) > _MAX_OFFICE_ENTRIES or sum(entry.file_size for entry in entries) > _MAX_OFFICE_BYTES:
                raise KnowledgeParsingError("DOCX 展开后超过解析上限")
            body = _read_xml(archive, "word/document.xml").find(_WORD_NS + "body")
            if body is None:
                raise KnowledgeParsingError("DOCX 缺少正文部件")
            for block in _word_blocks(body):
                if block.tag != _WORD_NS + "tbl":
                    yield from _word_text(block).split("\n")
                    continue
                yield "〔表格开始〕"
                for row in block.findall(_WORD_NS + "tr"):
                    cells = [
                        "\n".join(map(_word_text, cell.iter(_WORD_NS + "p")))
                        for cell in row.findall(_WORD_NS + "tc")
                    ]
                    yield "表格行 " + json.dumps(cells, ensure_ascii=False)
                yield "〔表格结束〕"
    except (BadZipFile, DefusedXmlException, ParseError, KeyError, NotImplementedError, RuntimeError) as exc:
        raise KnowledgeParsingError("DOCX 正文无法读取") from exc


def text_comparison_lines(content: bytes) -> Iterator[str]:
    """以原件编码解码文本，保留行、缩进和空行。"""
    yield from _decode_text(content).splitlines()


def _table_rows(rows: Iterable[tuple[int, int, Sequence[object]]]) -> Iterator[_Span]:
    """把首个有内容的行作为列名，识别重复表头并保留数值原样。"""
    header: list[str] = []
    for first, last, values in rows:
        if last > _MAX_ROWS or len(values) > _MAX_COLUMNS:
            raise KnowledgeParsingError(f"表格超过 {_MAX_ROWS} 行或 {_MAX_COLUMNS} 列，请拆分后上传")
        cells = [str(value).strip() if value is not None else "" for value in values]
        while cells and not cells[-1]:
            cells.pop()
        if not cells:
            continue
        if not header:
            header = cells
            yield _Span(first, last, "列名：" + " | ".join(cells), len(cells))
        elif cells != header:
            fields = []
            for index, cell in enumerate(cells):
                if not cell:
                    continue
                column = get_column_letter(index + 1)
                title = header[index] if index < len(header) else ""
                fields.append(f"{column}列 {title}：{cell}" if title else f"{column}列：{cell}")
            yield _Span(first, last, " | ".join(fields), len(cells))


def _csv_chunks(text: str) -> Iterator[ParsedKnowledgeChunk]:
    """保留带引号字段中的分隔符及换行，位置采用实际文件行号。"""
    dialect: type[csv.Dialect] | str
    try:
        dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t")
    except csv.Error:
        header = next((line for line in StringIO(text) if line.strip()), "")
        try:
            dialect = csv.Sniffer().sniff(header, delimiters=",;\t")
        except csv.Error:
            dialect = "excel"
    reader = csv.reader(StringIO(text, newline=""), dialect=dialect, strict=True)

    def physical_rows() -> Iterator[tuple[int, int, Sequence[object]]]:
        """跟踪跨物理行的 CSV 记录，给出包含两端的行号。"""
        start = 1
        for row in reader:
            yield start, reader.line_num, row
            start = reader.line_num + 1

    yield from _pack_spans(_table_rows(physical_rows()), {"kind": "csv"}, range_key="row")


def _worksheet_metadata(
    archive: ZipFile, path: str,
) -> tuple[dict[tuple[int, int], tuple[int, int]], set[tuple[int, int]], int]:
    """读取合并区域和无缓存公式的位置，为只读工作表补足语义。"""
    merges: dict[tuple[int, int], tuple[int, int]] = {}
    missing: set[tuple[int, int]] = set()
    width = 0
    with archive.open(path) as source:
        for _, element in iterparse(source, events=("end",)):
            if element.tag == _SHEET_NS + "c":
                row, column = coordinate_to_tuple(element.attrib["r"])
                if row > _MAX_ROWS or column > _MAX_COLUMNS:
                    raise KnowledgeParsingError(f"工作表超过 {_MAX_ROWS} 行或 {_MAX_COLUMNS} 列，请拆分后上传")
                width = max(width, column)
                cached = element.find(_SHEET_NS + "v")
                if element.find(_SHEET_NS + "f") is not None and (cached is None or cached.text is None):
                    missing.add((row, column))
                element.clear()
            elif element.tag == _SHEET_NS + "row":
                if int(element.get("r", "0")) > _MAX_ROWS:
                    raise KnowledgeParsingError(f"工作表超过 {_MAX_ROWS} 行，请拆分后上传")
                element.clear()
            elif element.tag == _SHEET_NS + "mergeCell":
                left, top, right, bottom = range_boundaries(element.attrib["ref"])
                if (bottom > _MAX_ROWS or right > _MAX_COLUMNS
                        or len(merges) + (bottom - top + 1) * (right - left + 1) > _MAX_MERGED_CELLS):
                    raise KnowledgeParsingError("工作表合并区域超过解析上限，请拆分后上传")
                width = max(width, right)
                for row in range(top, bottom + 1):
                    for column in range(left, right + 1):
                        merges[row, column] = (top, left)
                element.clear()
    return merges, missing, width


def _worksheet_rows(
    rows: Iterable[Sequence[object]],
    merges: dict[tuple[int, int], tuple[int, int]],
    missing: set[tuple[int, int]],
    width: int,
) -> Iterator[tuple[int, int, Sequence[object]]]:
    """按合并区域引用左上角的显示值，公式仅使用原件提供的缓存。"""
    anchors: dict[tuple[int, int], object] = {}
    for row_no, row in enumerate(rows, 1):
        values = []
        for column in range(1, width + 1):
            position = (row_no, column)
            anchor = merges.get(position)
            value = row[column - 1] if column <= len(row) else None
            if position in missing:
                value = _MISSING_FORMULA_VALUE
            if anchor == position:
                anchors[anchor] = value
            elif anchor is not None:
                value = anchors.get(anchor)
            values.append(value)
        yield row_no, row_no, values


def _xlsx_sheet_paths(archive: ZipFile) -> dict[str, str]:
    """解析实际工作表关系并限制工作簿包含的部件数。"""
    workbook_path = "xl/workbook.xml"
    workbook_root = _read_xml(archive, workbook_path)
    names = _package_targets(archive, workbook_path)
    paths = {
        sheet.attrib["name"]: names[sheet.attrib[_REL_ID]]
        for sheet in workbook_root.findall(f"{_SHEET_NS}sheets/{_SHEET_NS}sheet")
    }
    if len(paths) > _MAX_SHEETS:
        raise KnowledgeParsingError(f"XLSX 超过 {_MAX_SHEETS} 张工作表，请拆分后上传")
    return paths


def xlsx_comparison_lines(content: bytes) -> Iterator[str]:
    """按工作表及单元格输出稳定内容，公式使用原文而非易变的缓存。"""
    try:
        with ZipFile(BytesIO(content)) as archive:
            entries = archive.infolist()
            if len(entries) > _MAX_OFFICE_ENTRIES or sum(entry.file_size for entry in entries) > _MAX_OFFICE_BYTES:
                raise KnowledgeParsingError("XLSX 展开后超过解析上限")
            paths = _xlsx_sheet_paths(archive)
            workbook = load_workbook(BytesIO(content), read_only=True, data_only=False, keep_links=False)
            try:
                for index, sheet in enumerate(workbook.worksheets, 1):
                    title = "工作表 " + json.dumps(sheet.title, ensure_ascii=False)
                    yield f"{title} · 顺序 {index}"
                    merges, _, width = _worksheet_metadata(archive, paths[sheet.title])
                    merge_ends = {start: end for end, start in merges.items()}
                    for (top, left), (bottom, right) in sorted(merge_ends.items()):
                        yield f"{title} · 合并 {get_column_letter(left)}{top}:{get_column_letter(right)}{bottom}"
                    if not width:
                        continue
                    sheet.reset_dimensions()
                    for row in sheet.iter_rows(max_col=width):
                        for cell in row:
                            value = cell.value
                            if value is not None:
                                kind = "公式" if cell.data_type == "f" else "值"
                                yield f"{title} · {cell.coordinate} · {kind}：{_xlsx_value(value)}"
            finally:
                workbook.close()
    except (BadZipFile, DefusedXmlException, InvalidFileException, KeyError, IndexError, NotImplementedError,
            OSError, ParseError, RuntimeError, TypeError, ValueError) as exc:
        raise KnowledgeParsingError("XLSX 单元格无法读取") from exc


def _xlsx_value(value: object) -> str:
    """保留数字和文本的类型差别，稳定表示特殊公式和多行文本。"""
    if isinstance(value, ArrayFormula):
        value = {"公式": value.text, "范围": value.ref}
    elif isinstance(value, DataTableFormula):
        value = dict(value)
    return json.dumps(value, ensure_ascii=False, default=str)


def _xlsx_chunks(archive: ZipFile, content: bytes) -> Iterator[ParsedKnowledgeChunk]:
    """读取 XLSX 缓存显示值和真实工作表位置，避免执行工作簿公式。"""
    paths = _xlsx_sheet_paths(archive)
    workbook = load_workbook(BytesIO(content), read_only=True, data_only=True, keep_links=False)
    try:
        for sheet in workbook.worksheets:
            merges, missing, width = _worksheet_metadata(archive, paths[sheet.title])
            sheet.reset_dimensions()  # 部分生成器把工作表范围固定写成 A1，读取实际行以免遗漏正文。
            rows = _worksheet_rows(sheet.iter_rows(values_only=True), merges, missing, width)
            location = {"kind": "xlsx", "sheet": sheet.title}
            yield from _pack_spans(_table_rows(rows), location, range_key="row", context=f"工作表：{sheet.title}")
    finally:
        workbook.close()


def _pptx_chunks(archive: ZipFile) -> Iterator[ParsedKnowledgeChunk]:
    """保留 PPTX 中的展示顺序和幻灯片号。"""
    path = "ppt/presentation.xml"
    presentation = _read_xml(archive, path)
    relationships = _package_targets(archive, path)
    slides = presentation.findall(f"{_PRESENTATION_NS}sldIdLst/{_PRESENTATION_NS}sldId")
    if len(slides) > _MAX_SLIDES:
        raise KnowledgeParsingError(f"PPTX 超过 {_MAX_SLIDES} 页，请拆分后上传")
    for number, slide in enumerate(slides, 1):
        root = _read_xml(archive, relationships[slide.attrib[_REL_ID]])
        paragraphs = ("".join(node.text or "" for node in paragraph.iter(_DRAWING_NS + "t"))
                      for paragraph in root.iter(_DRAWING_NS + "p"))
        spans = (_Span(index, index, text) for index, text in enumerate(paragraphs, 1))
        yield from _pack_spans(spans, {"kind": "pptx", "slide": number})


class _HTMLText(HTMLParser):
    """离线保留 HTML 正文，忽略不参与检索的活动与隐藏内容。"""

    _ignored = {"head", "script", "style", "template", "noscript"}
    _blocks = {"article", "br", "dd", "div", "dt", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "li", "p", "pre",
               "section", "table", "tr", "ul", "ol"}

    def __init__(self) -> None:
        """按原文顺序收集可见文字。"""
        super().__init__(convert_charrefs=True)
        self._excluded: list[str] = []
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """保留块边界并进入需要跳过的元素。"""
        if tag in self._ignored:
            self._excluded.append(tag)
        elif not self._excluded and tag in self._blocks:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        """退出被忽略的元素，表格单元格之间保留分隔。"""
        if self._excluded and self._excluded[-1] == tag:
            self._excluded.pop()
        elif not self._excluded and tag in self._blocks:
            self.parts.append("\n")
        elif not self._excluded and tag in {"td", "th"}:
            self.parts.append("\t")

    def handle_data(self, data: str) -> None:
        """只保存正文字符。"""
        if not self._excluded:
            self.parts.append(data)


def _html_text(source: str) -> str:
    """提取净文本并保留原件中的段落及表格分隔。"""
    extractor = _HTMLText()
    extractor.feed(source)
    extractor.close()
    return "".join(extractor.parts)


def _email_chunks(content: bytes) -> Iterator[ParsedKnowledgeChunk]:
    """保留邮件主题、发件信息和主正文，附件仍由原件提供。"""
    message = BytesParser(policy=policy.default).parsebytes(content)
    if not isinstance(message, EmailMessage) or not message.keys() or message.defects:
        raise KnowledgeParsingError("邮件格式不完整或无法读取")
    headers = [f"{name}：{message[name]}" for name in ("Subject", "From", "To", "Date") if message[name]]
    part = message.get_body(preferencelist=("plain", "html"))
    if part is None or part.defects:
        raise KnowledgeParsingError("邮件没有可读取的正文")
    body = part.get_content()
    if not isinstance(body, str) or not body.strip():
        raise KnowledgeParsingError("邮件没有可读取的正文")
    if part.get_content_type() == "text/html":
        body = _html_text(body)
    spans = _prose_spans(("\n".join(headers) + "\n\n" + body).splitlines())
    yield from _pack_spans(spans, {"kind": "eml", "part": "body"})


def _document_chunks(
    extension: str, content: bytes, ocr: _OcrCommands | None, visual_service_url: str | None,
) -> Generator[ParsedKnowledgeChunk]:
    """选择与格式匹配的提取器，集中校验 Office 容器资源。"""
    if extension in {".txt", ".md", ".markdown"}:
        yield from _text_chunks(_decode_text(content), markdown=extension != ".txt")
    elif extension == ".csv":
        yield from _csv_chunks(_decode_text(content))
    elif extension == ".pdf":
        yield from _pdf_chunks(content, ocr, visual_service_url)
    elif extension in {".html", ".htm"}:
        spans = _prose_spans(_html_text(_decode_text(content)).splitlines())
        yield from _pack_spans(spans, {"kind": "html"})
    elif extension == ".eml":
        yield from _email_chunks(content)
    elif extension in {".docx", ".xlsx", ".pptx"}:
        with ZipFile(BytesIO(content)) as archive:
            entries = archive.infolist()
            if (len(entries) > _MAX_OFFICE_ENTRIES or sum(item.file_size for item in entries) > _MAX_OFFICE_BYTES):
                raise KnowledgeParsingError("Office 文件展开后超过解析上限，请拆分后上传")
            archive.getinfo("[Content_Types].xml")
            if extension == ".docx":
                yield from _docx_chunks(archive, ocr)
            elif extension == ".xlsx":
                yield from _xlsx_chunks(archive, content)
            else:
                yield from _pptx_chunks(archive)
    else:
        raise KnowledgeParsingError(f"原生解析暂不支持 {extension or '无扩展名文件'}")


def parse_knowledge_document(
    filename: str,
    content: bytes,
    *,
    tesseract_command: str | None = None,
    pdftoppm_command: str | None = None,
    ocr_language: str = "chi_sim+eng",
    visual_service_url: str | None = None,
    image_runtime: ImageRuntime | None = None,
    max_chunk_characters: int = _CHUNK_CHARS,
    long_span_overlap_characters: int = _OVERLAP_CHARS,
    structured: bool = False,
    parent_limit: int = 1500,
) -> list[ParsedKnowledgeChunk]:
    """从知识库原件生成文本及真实位置，遇到解析缺口时终止本次构建。

    Args:
        filename: 原件文件名，用于确定解析格式。
        content: 经对象存储读回的原件字节。
        tesseract_command: 部署方配置的 Tesseract 可执行文件。
        pdftoppm_command: 部署方配置的 Poppler pdftoppm 可执行文件。
        ocr_language: 部署方已安装的 Tesseract 语言标识，支持加号连接。
        visual_service_url: 可选内部视觉解析服务地址；未配置时沿用现有 OCR。
        structured: 建立批次内的父子关系，供文控结构树读取。

    Returns:
        按原件阅读顺序排列的非空片段。

    Raises:
        KnowledgeParsingError: 文件损坏、超限、格式不受支持或没有可用文本。
    """
    if not content or len(content) > _MAX_INPUT_BYTES:
        raise KnowledgeParsingError(f"文件为空或超过原生解析上限 {_MAX_INPUT_BYTES // _MIB} MiB")
    extension = PurePath(filename).suffix.lower()
    ocr = None
    if extension == ".pdf" and (pdftoppm_command or tesseract_command):
        if not pdftoppm_command or not tesseract_command or not re.fullmatch(r"\w+(?:\+\w+)*", ocr_language):
            raise KnowledgeParsingError("PDF OCR 需要有效的两个本机程序及语言配置")
        ocr = _OcrCommands(pdftoppm_command, tesseract_command, ocr_language, image_runtime)
    if extension == ".docx" and tesseract_command:
        if not re.fullmatch(r"\w+(?:\+\w+)*", ocr_language):
            raise KnowledgeParsingError("Word OCR 需要有效的语言配置")
        ocr = _OcrCommands("", tesseract_command, ocr_language, image_runtime)
    if not 256 <= max_chunk_characters <= 2048 or not 0 <= long_span_overlap_characters <= 128:
        raise KnowledgeParsingError("无效的原生分块配置")
    # 解析在线程中运行；ContextVar 使不同知识库的分块配置不会相互串用。
    chunk_token = _chunk_characters.set(max_chunk_characters)
    overlap_token = _overlap_characters.set(long_span_overlap_characters)
    chunks: list[ParsedKnowledgeChunk] = []
    source = _document_chunks(extension, content, ocr, visual_service_url)
    try:
        for chunk in source:
            if len(chunks) >= _MAX_CHUNKS:
                raise KnowledgeParsingError(f"文件超过 {_MAX_CHUNKS} 个片段的解析上限，请拆分后上传")
            chunks.append(chunk)
    except KnowledgeParsingError:
        raise
    except (
        OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, SyntaxError, RuntimeError,
        csv.Error, PyPdfError, BadZipFile, ParseError, DefusedXmlException, InvalidFileException,
    ) as exc:
        raise KnowledgeParsingError(f"文件内容无法读取或与 {extension or '文件扩展名'} 格式不符") from exc
    finally:
        source.close()
        _chunk_characters.reset(chunk_token)
        _overlap_characters.reset(overlap_token)
    if not chunks:
        raise KnowledgeParsingError("文件没有可用于建立索引的正文")
    if ocr and ocr.fallback and chunks[0].positions and isinstance(chunks[0].positions[0], dict):
        chunks[0].positions[0]["visual_fallback"] = True
    return structure_chunks(chunks, parent_limit) if structured and extension in {".pdf", ".docx"} else chunks
