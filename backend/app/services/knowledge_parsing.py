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

from app.core.errors import ApplicationError
from app.schemas.knowledge import KnowledgeChunkStrategy
from app.services.image_understanding import ImageRuntime, Transcription, review_reason, understand
from app.services.knowledge_figures import FigureStore, figure_notes, flow_scope
from app.services.knowledge_layout import PageLayout, read_layout
from app.services.knowledge_panels import panel_count, read_panel
from app.services.knowledge_regions import PdfBounds, RelativeBox, parallel_images, screen_rows, screen_scale
from app.services.knowledge_resume import ResumeSection, resume_sections
from app.services.knowledge_review import ReviewQueue, Ticket, markdown_tables, regional_review
from app.services.knowledge_review_batch import ReviewSession
from app.services.knowledge_strategy import ChunkOptions, new_unit
from app.services.knowledge_text import screen_evidence
from app.services.knowledge_visual import VisualPage, VisualParsingError, recognize_visual_page
from app.services.model_discovery import MediaDraft, image_generator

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
_MIN_REVIEW_SECONDS = 8
_SINGLE_REVIEW_SECONDS = 30
_MAX_OCR_IMAGE_PIXELS = 24_000_000
_OCR_MAX_PX = 2400
_OCR_RENDER_SECONDS = 15
_OCR_RECOGNITION_SECONDS = 25
_OCR_DOCUMENT_SECONDS = 150
_SCREEN_DOCUMENT_SECONDS = 10.0
_MIN_SCREEN_SIDE = 96
_MIN_SCREEN_RETAINED = 0.70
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
_options: ContextVar[ChunkOptions | None] = ContextVar("chunk_options", default=None)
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
_SENTENCE_END = re.compile(r'(?:[。！？；]+|[.!?;](?=\s|[”’"]|$))[”’"」』）】]*')
_SOFT_BREAK = re.compile(r"[，、]|,(?!\d)|\s")
_PAGE_FOOTER = re.compile(r"(.{1,128}?)\s+(\d{1,4})\s*/\s*(\d{1,4})")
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


def _image_groups(chunks: list[ParsedKnowledgeChunk], limit: int) -> tuple[dict[int, int], dict[int, str]]:
    """按原件段号关联紧邻的说明与同图转录，整体放得下时才预留父块空间。"""
    reserve: dict[int, int] = {}
    labels: dict[int, str] = {}
    previous: dict[str, object] = {}
    group_start = 0
    group_size = 0
    for index, item in enumerate(chunks):
        first = item.positions[0] if item.positions else None
        pos = first if isinstance(first, dict) else {}
        if pos.get("kind") == "docx" and pos.get("image") and pos.get("paragraph_start"):
            same = all(pos.get(k) == previous.get(k) for k in ("section", "image", "paragraph_start", "table"))
            if not same:
                group_start = index
                group_size = 0
                end = previous.get("paragraph_end")
                if (isinstance(end, int) and pos["paragraph_start"] in (end, end + 1)
                        and previous.get("section") == pos.get("section") and not previous.get("image")
                        and not previous.get("table") and not pos.get("table")):
                    caption = chunks[index - 1].text.splitlines()[-1].strip()
                    if caption and len(caption) <= _MAX_CONTEXT_CHARS and not caption.startswith("章节："):
                        group_start = index - 1
                        group_size = len(chunks[group_start].text)
                        labels[index] = caption
            elif index - 1 in labels:
                labels[index] = labels[index - 1]
            group_size += len(item.text)
            if group_size <= limit:
                reserve[group_start] = group_size
        previous = pos
    return reserve, labels


def apply_strategy(chunks: list[ParsedKnowledgeChunk], options: ChunkOptions) -> None:
    """仅借相邻同节正文，检索线索不改变引用正文与坐标。"""
    positions = [c.positions[0] if c.positions and isinstance(c.positions[0], dict) else {} for c in chunks]
    for i, pos in enumerate(positions):
        table = pos.get("table") or pos.get("layout_type") == "image_table" or "row_start" in pos
        image = pos.get("image") or pos.get("figure_id") or pos.get("ocr") or pos.get("generated")
        count = options.table_sentences if table else options.image_sentences if image else 0
        hints: list[str] = []
        section = str(pos.get("section") or "").strip()
        if count:
            for j, field in ((i - 1, "before"), (i + 1, "after")):
                if not 0 <= j < len(chunks):
                    continue
                other = positions[j]
                if any(other.get(k) != pos.get(k) for k in ("page", "section", "panel")):
                    continue
                if any(k in other for k in ("table", "row_start", "image", "figure_id", "ocr", "generated")):
                    continue
                text = chunks[j].text.removeprefix(f"章节：{section}\n").strip()
                sentences = re.split(r"(?<=[。！？；!?])|\n+", text)
                lines = [s.strip() for s in sentences if s.strip()]
                label = "".join(lines[-count:] if j < i else lines[:count])
                if label and len(label) <= _MAX_CONTEXT_CHARS:
                    pos[field] = label
                    hints.append(label)
        title = section.split(" / ")[-1] or chunks[i].text.split("\n")[0].strip()
        if options.keywords:
            words = re.findall(r"[A-Za-z][A-Za-z0-9_.-]{1,30}|[\u4e00-\u9fff]{2,12}", title)
            pos["keywords"] = list(dict.fromkeys(words))[:5]
            hints.extend(pos["keywords"])
        if options.questions and 1 < len(title) <= 40:
            question = f"{title}有哪些要点？"
            pos["suggested_question"] = question
            hints.append(question)
        if hints:
            pos["search_hints"] = hints


def structure_chunks(chunks: list[ParsedKnowledgeChunk], parent_limit: int = 1500) -> list[ParsedKnowledgeChunk]:
    """在同一索引批次内用连续子块表示父块，不重复写入或向量化父正文。"""
    result: list[ParsedKnowledgeChunk] = []
    previous: tuple[object, ...] = ()
    parent = size = 0
    reserve, labels = _image_groups(chunks, parent_limit)
    for index, item in enumerate(chunks):
        first = item.positions[0] if item.positions else {}
        pos = first if isinstance(first, dict) else {}
        key = (pos.get("page"), pos.get("panel"), pos.get("section"), flow_scope(pos))
        if previous != key or size + reserve.get(index, len(item.text)) > parent_limit:
            parent += 1
            size = 0
        previous = key
        size += len(item.text)
        extra: dict[str, object] = {"parent_id": parent}
        if index in labels:
            extra["image_context"] = labels[index]
        if pos.get("ocr") and pos.get("layout_type") != "image_table":
            body = item.text.removeprefix("章节：").split("，图片文字\n", 1)[-1]
            # 架构图中的接口缩写常常各占一行，不能仅凭英文短行就判定乱码。
            if pos.get("figure_type") == "architecture":
                body = re.sub(r"(?m)^(?:[A-Z][A-Z0-9]{1,9}|[.、…]{2,})$", "", body)
            if review_reason(body) == "noise":
                extra["ocr_warning"] = "noise"
        result.append(ParsedKnowledgeChunk(item.text, [
            {**entry, **extra} if isinstance(entry, dict) else entry for entry in item.positions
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
    figures: FigureStore | None = None
    layout_enabled: bool = False
    layout: PageLayout | None = None
    queue: ReviewQueue | None = None
    screen_remaining: float = _SCREEN_DOCUMENT_SECONDS
    reviews: ReviewSession = field(default_factory=ReviewSession)

    @property
    def allowance(self) -> float:
        """视觉等待只补偿一次，不得无限延长本地识别时限。"""
        return min(self.visual_seconds, _SMART_VISUAL_SECONDS)


def _review_image(
    commands: _OcrCommands, image: Path, text: str, mixed: bool, deadline: float, context: str = "",
    ticket: Ticket | None = None,
) -> tuple[Transcription, str]:
    """服务失败时保留已有 OCR，避免空转录覆盖可检索的原文。"""
    runtime = commands.runtime
    if runtime and (model := runtime.choose(text, mixed, context, table_detected=bool(ticket and ticket.grid))):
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
            if remaining < _MIN_REVIEW_SECONDS:
                commands.fallback.add("budget")
                return Transcription(text=""), ""
            # 避免一张内容密集的截图耗尽后续所有图片的复核时间。
            deadline = min(started + remaining, deadline + remaining, started + _SINGLE_REVIEW_SECONDS)
        try:
            if ticket and (ticket.panels or ticket.grid or ticket.marks):
                result = regional_review(ticket, model, deadline)
            else:
                result = understand(image, runtime.policy, model, deadline, context)
            if result.text.strip() or result.description.strip() or result.relations():
                commands.failures.pop(key, None)
                return result, model.model
            raise VisualParsingError("图文模型返回空内容")
        except ApplicationError as exc:
            if strict:
                raise
            if exc.code == "MODEL_TIMEOUT":
                if runtime.policy.mode == "smart":
                    runtime.auth_warning = str(exc)
                if remaining - (monotonic() - started) < _MIN_REVIEW_SECONDS:
                    commands.fallback.add("budget")
                else:
                    commands.failures[key] = commands.failures.get(key, 0) + 1
                    commands.fallback.add("vision")
            else:
                runtime.auth_warning = str(exc)
                commands.failures[key] = _MAX_VISUAL_FAILURES
                commands.fallback.add("vision")
        except VisualParsingError as exc:
            if runtime.policy.mode == "deep":
                raise KnowledgeParsingError("深度解析失败，请检查图文模型连接或返回格式") from exc
            commands.failures[key] = commands.failures.get(key, 0) + 1
            commands.fallback.add("vision")
        finally:
            if not strict:
                commands.visual_seconds += monotonic() - started
    return Transcription(text=""), ""


def _run_reviews(commands: _OcrCommands, queue: ReviewQueue) -> None:
    """先处理高价值图片，推理过程不改变任何分块序号。"""
    if queue.skipped:
        commands.fallback.add("capacity")
    items = sorted((t for t in queue.items.values() if t.size), key=lambda item: -item.priority)
    if queue.runtime.policy.mode == "precise":
        def read(ticket: Ticket, model: MediaDraft, deadline: float) -> Transcription:
            """同一批次仅共享只读策略，每张图独立验证结果。"""
            if ticket.panels or ticket.grid or ticket.marks:
                return regional_review(ticket, model, deadline)
            return understand(ticket.path, queue.runtime.policy, model, deadline, ticket.context)

        if items:
            commands.reviews.run(items, queue.runtime, read)
        if commands.reviews.failed or commands.reviews.stopped:
            commands.fallback.add("vision")
    else:
        for ticket in items:
            if _SMART_VISUAL_SECONDS - commands.visual_seconds < _MIN_REVIEW_SECONDS:
                commands.fallback.add("budget")
                break
            ticket.result, ticket.model = _review_image(
                commands, ticket.path, ticket.text, ticket.mixed, monotonic() + _SMART_VISUAL_SECONDS,
                ticket.context, ticket,
            )
    for ticket in items:
        if ticket.model and ticket.fragments and commands.figures:
            with Image.open(ticket.path) as image:
                for index, box in enumerate(ticket.marks, 1):
                    if ticket.fragments[index - 1]:
                        target = image.crop(box)
                        target = target.resize((target.width * 2, target.height * 2))
                        commands.figures.capture_pixels(f"{ticket.key}-mark-{index}", target)
        if ticket.model and ticket.nodes and commands.figures:
            commands.figures.discard(ticket.key)
            with Image.open(ticket.path) as image:
                for index, panel in enumerate(ticket.panels, 1):
                    commands.figures.capture_pixels(f"{ticket.key}-part-{index}", image.crop(panel.box))


@dataclass
class _ReviewSlot:
    """原件顺序上的占位，重复图片只共用检测结果，不共用段落和页码。"""

    ticket: Ticket
    origin: dict[str, object]
    local: list[ParsedKnowledgeChunk]
    original: str = ""


type _Part = ParsedKnowledgeChunk | _ReviewSlot


def _descriptions(result: Transcription, location: Mapping[str, object], name: str) -> Iterator[ParsedKnowledgeChunk]:
    """模型解读使用独立片段与来源，不冒充原文。"""
    notes, info = figure_notes(result)
    if result.figure_type == "screenshot" and not result.ordered_steps():
        return
    if result.figure_type == "other" and re.search(
        r"(?:无|没有|未发现|未见)(?:明确|明显|可见)?(?:箭头|流程|连线)", notes,
    ):
        return
    if notes:
        yield from _pack_spans(_prose_spans(notes.splitlines()),
                               {**location, **info, "generated": True, "visual_model": name},
                               context="模型生成的图表描述")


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
    tsv = image.with_suffix(".tsv")
    options = ["-c", "tessedit_create_tsv=1", "-c", "tessedit_create_txt=1"] if commands.layout_enabled else []
    commands.layout = None
    try:
        _run_ocr_program([commands.recognizer, str(image), str(prefix), "-l", commands.language, *options],
                         label, deadline, _OCR_RECOGNITION_SECONDS)
        if result.stat().st_size > _MAX_OCR_TEXT_BYTES:
            raise KnowledgeParsingError(f"{label} OCR 输出超过文本限额")
        text = result.read_text(encoding="utf-8").strip()
        if options:
            try:
                if tsv.is_file() and tsv.stat().st_size <= _MAX_LAYOUT_BYTES:
                    commands.layout = PageLayout.from_tsv(tsv.read_text(encoding="utf-8"))
            except (OSError, ValueError, OverflowError):
                commands.layout = None
            finally:
                tsv.unlink(missing_ok=True)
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
    """先合并完整句，长句才按行或分句拆分；重叠预算不能制造半句开头。"""
    offset = 0
    overlap = min(_overlap_characters.get(), limit // 2)
    while len(text) - offset > limit:
        cap = offset + limit
        floor = offset + limit // 2
        # 多看一个字符，避免把刚好落在上限的域名或小数点误判成句末。
        ends = [m.end() for m in _SENTENCE_END.finditer(text, offset, cap + 1) if m.end() <= cap]
        if ends and (ends[-1] > floor or len(text) - ends[-1] <= limit):
            end = ends[-1]
            start = next(i for i in ends if i >= end - overlap)
            # 下一句过长时不让重复内容挤占新正文。
            if start < end and not _SENTENCE_END.search(text, end, start + limit):
                start = end
        else:
            line = text.rfind("\n", floor, cap)
            soft = [m.end() for m in _SOFT_BREAK.finditer(text, floor, cap)]
            end = line + 1 if line >= 0 else soft[-1] if soft else cap
            # 无自然边界的连续长串仍按字符兜底，保留原有跨块检索能力。
            start = end if line >= 0 or soft else end - overlap
        yield text[offset:end].strip()
        offset = start
    if remainder := text[offset:].strip():
        yield remainder


def _pack_spans(
    spans: Iterable[_Span],
    location: Mapping[str, object],
    *,
    range_key: str = "",
    context: str = "",
    heading_paragraph: int | None = None,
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
        # Word 的章节路径已含末级标题。仅去除完全相同的独立标题，避免吞掉同名正文。
        if start == heading_paragraph and context and len(context) <= _MAX_CONTEXT_CHARS:
            title = str(location.get("section", "")).rsplit(" / ", 1)[-1]
            if title and body.partition("\n")[0] == title:
                body = body.partition("\n")[2]
                if not body:
                    return ParsedKnowledgeChunk(prefix.rstrip(), [position])
        return ParsedKnowledgeChunk(body if prefix and (body == prefix.strip() or body.startswith(prefix))
                                    else prefix + body, [position])

    for span in spans:
        body = span.text.strip()
        if not body:
            continue
        keep_title = first == heading_paragraph and len(pieces) == 1
        boundary = range_key != "row" and not keep_title and new_unit(_options.get(), body)
        if pieces and (boundary or size + len(body) + 1 > limit or (range_key == "row" and span.first > last + 1)):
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
            options = _options.get()
            if start and options and options.boundary in {"step", "project"} and new_unit(options, line.strip()):
                yield _Span(start, index - 1, "\n".join(lines[start - 1 : index - 1]))
                start = 0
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


_PDF_WRAP_MIN_CHARS = 16
_PDF_MARGIN = re.compile(r"©[^\n]{0,68}版权所有\s*\d{1,4}")
_PDF_ITEM = re.compile(r"^(?:[（(][一二三四五六七八九十\d]+[)）]|[•●■◆✓✔※▪▶-]|\d+[、.)）]|第.{1,8}[章节条])")


def _pdf_lines(text: str) -> Iterator[str]:
    """按原物理行判断中文折行，避免合并后的长文本继续吸收短标签。"""
    previous = ""
    group: list[str] = []
    for raw in text.splitlines():
        line = re.sub(r"^[\uf06c\uf0fc]\s+", "• ", raw.strip())
        # 行尾连词后的英文通常是并列宾语，保留中英文之间的空格。
        mixed = previous.endswith(("和", "与", "及", "或")) and re.match(r"[A-Za-z]", line)
        wraps = (
            len(previous) >= _PDF_WRAP_MIN_CHARS
            and not _numbered_heading(previous)
            and not _numbered_heading(line)
            and not _PDF_ITEM.match(line)
            and not re.search(r"[|\t]| {2,}|\.{4}", previous + line)
            and re.search(r'[\u3400-\u9fff，、“"（]$', previous)
            and (mixed or re.match(r"[\u3400-\u9fff，。；、）”]", line))
        )
        if group and not wraps:
            yield "".join(group)
            group.clear()
        group.append(" " + line if wraps and mixed else line)
        previous = line
    if group:
        yield "".join(group)


_TOC_ENTRY = re.compile(r"(.+?)\s*(?:[.·…]\s*){2,}(\d{1,5})")
_MAX_LAYOUT_BYTES = 4 * _MIB
_LAYOUT_SECONDS = 3
_LAYOUT_DOCUMENT_SECONDS = 10
_MAX_TOC_LINE = 2048


def _toc_groups(text: str) -> list[list[_Span]]:
    """只对整页明确的目录分组，避免误删普通段落中的省略号。"""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < 3 or "".join(lines[0].split()) != "目录":
        return []
    groups = [[_Span(1, 1, lines[0])]]
    for index, line in enumerate(lines[1:], 2):
        if len(line) > _MAX_TOC_LINE:
            return []
        match = _TOC_ENTRY.fullmatch(line)
        if not match:
            return []
        title, page = match.groups()
        if index > 2 and re.match(r"第\S{1,8}章", title):
            groups.append([])
        groups[-1].append(_Span(index, index, f"{title.strip()}\t{page}"))
    return groups


def _page_layout(source: Path, page: int, commands: _OcrCommands, deadline: float) -> PageLayout | None:
    """使用同一套 Poppler 的版面数据，缺失时保留原文本提取结果。"""
    program = Path(commands.rasterizer)
    if program.name.lower() not in {"pdftoppm", "pdftoppm.exe"}:
        return None
    tool = program.with_name("pdftotext" + program.suffix)
    target = source.with_suffix(".xml")
    try:
        _run_ocr_program([str(tool), "-bbox-layout", "-cropbox", "-f", str(page), "-l", str(page),
                          str(source), str(target)], "PDF 版面", deadline, _LAYOUT_SECONDS)
        if target.stat().st_size <= _MAX_LAYOUT_BYTES:
            pages = read_layout(target.read_bytes())
            if len(pages) == 1:
                return pages[0]
    except (KnowledgeParsingError, OSError, ValueError, KeyError, ParseError, DefusedXmlException):
        return None
    finally:
        target.unlink(missing_ok=True)
    return None


def _located(chunks: Iterable[ParsedKnowledgeChunk], layout: PageLayout | None) -> Iterator[ParsedKnowledgeChunk]:
    """生成描述不借用其他来源的文字坐标。"""
    for chunk in chunks:
        position = cast(dict[str, object], chunk.positions[0])
        if layout and position.get("ocr_source") != "vision":
            boxes = layout.boxes(chunk.text)
            if not boxes and position.get("section") and chunk.text.startswith(str(position["section"]) + "\n"):
                boxes = layout.boxes(chunk.text.partition("\n")[2])
            if boxes:
                position.update(coordinate_system="page_ratio", boxes=boxes)
        yield chunk


def _pdf_sections(
    text: str, location: dict[str, object], sections: Sequence[ResumeSection] = (),
) -> Iterator[ParsedKnowledgeChunk]:
    """在物理页内保留编号小节边界，原件仍可按页定位。"""
    if sections:
        for part in sections:
            origin = {**location, "section": part.title or "基本信息"}
            if not part.items:
                yield ParsedKnowledgeChunk(part.title, [origin])
                continue
            spans = (_Span(i, i, line) for i, line in enumerate(part.items))
            yield from _pack_spans(spans, origin, context=part.title)
        return
    stack: list[tuple[int, str]] = []
    section = ""
    pending: list[str] = []
    # 版权页眉留在位置元数据中，不单独作为一个回答片段；只有页眉时仍保留页面证据。
    first, _, rest = text.partition("\n")
    if not location.get("ocr") and rest.strip() and _PDF_MARGIN.fullmatch(first.strip()):
        location = {**location, "running_header": first.strip()}
        text = rest
    groups = _toc_groups(text)
    if groups:
        for group in groups:
            title = group[0].text.split("\t")[0]
            yield from _pack_spans(group, {**location, "layout_type": "toc", "section": title})
        return
    lines: Iterable[str] = text.splitlines()
    if not location.get("ocr"):
        if location.get("running_footer") and first == location.get("running_header"):
            # 首页标题有检索价值，不能和下一行短标签拼成一个词。
            lines = [first, *_pdf_lines(rest)]
        else:
            lines = _pdf_lines(text)
    for line in lines:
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


def _screen_rows_for_panel(panels: list[ParsedKnowledgeChunk], index: int) -> list[ParsedKnowledgeChunk]:
    """按真实分区聚合局部 OCR，复核失败时仅回退本区。"""
    return [row for row in panels if row.positions and isinstance(row.positions[0], dict)
            and row.positions[0].get("panel") == index]


def _screen_chunks(
    commands: _OcrCommands, image: Path, page: int, boxes: Sequence[RelativeBox], deadline: float, original: str,
) -> list[ParsedKnowledgeChunk]:
    """拆开串栏的并排截图，任一局部不可信时沿用整页 OCR，不增加外部请求。"""
    if not boxes or commands.screen_remaining <= 0:
        return []
    started = monotonic()
    until = min(deadline, started + commands.screen_remaining)
    results: list[list[str]] = []
    decorations: list[list[tuple[str, str]]] = []
    try:
        with TemporaryDirectory(dir=image.parent) as directory, Image.open(image) as raster:
            pixels = []
            for left, top, right, bottom in boxes:
                box = (round(left * raster.width), round(top * raster.height),
                       round(right * raster.width), round(bottom * raster.height))
                pixels.append(box)
                with raster.crop(box) as crop:
                    if min(crop.size) < _MIN_SCREEN_SIDE:
                        return []
                    base = _screen_tsv(commands, crop, Path(directory) / "base.png", until)
                    scale = screen_scale(base)
                    size = (round(crop.width * scale), round(crop.height * scale))
                    with crop.resize(size, Image.Resampling.LANCZOS) as zoom:
                        larger = _screen_tsv(commands, zoom, Path(directory) / "larger.png", until)
                    if not larger:
                        return []
                    icons: list[tuple[str, str]] = []
                    rows = screen_rows(base, enlarged=larger, scale=scale, image=crop, icons=icons)
                    decorations.append([(_OCR_CJK_SPACES.sub("", text), prefix) for text, prefix in icons])
                if not rows:
                    return []
                # 制表符是同排字段的分界，不能按普通中文排版空格合并。
                results.append(["\t".join(_OCR_CJK_SPACES.sub("", field) for field in row.split("\t")) for row in rows])
            retained = sum(ch.isalnum() for lines in results for line in lines for ch in line)
            if retained < sum(ch.isalnum() for ch in original) * _MIN_SCREEN_RETAINED:
                return []
            chunks: list[ParsedKnowledgeChunk] = []
            for index, (rect, lines) in enumerate(zip(boxes, results, strict=True), 1):
                pos: dict[str, object] = {
                    "kind": "pdf", "page": page, "layout_type": "image_panel", "ocr_source": "image", "ocr": True,
                    "panel": index, "screen_count": len(boxes),
                    "coordinate_system": "page_ratio", "boxes": [list(rect)],
                }
                if decorations[index - 1]:
                    pos["screen_icons"] = decorations[index - 1]
                if commands.figures:
                    key = f"page-{page}-screen-{index}"
                    pos["figure_id"] = key
                    with raster.crop(pixels[index - 1]) as tile:
                        commands.figures.capture_pixels(key, tile)
                chunks.extend(_pack_spans((_Span(i, i, line) for i, line in enumerate(lines, 1)), pos))
            return chunks
    except (KnowledgeParsingError, OSError, ValueError, OverflowError, Image.DecompressionBombError):
        return []
    finally:
        commands.screen_remaining = max(0.0, commands.screen_remaining - (monotonic() - started))


def _screen_tsv(commands: _OcrCommands, crop: Image.Image, image: Path, deadline: float) -> str:
    """稀疏文字模式保留字段坐标，不污染整页定位使用的 PageLayout。"""
    if monotonic() >= deadline:
        raise KnowledgeParsingError("截图补读已超时")
    crop.save(image)
    tsv = image.with_suffix(".tsv")
    tsv.unlink(missing_ok=True)
    _run_ocr_program(
        [commands.recognizer, str(image), str(image.with_suffix("")), "-l", commands.language, "--psm", "11", "tsv"],
        "并排截图", deadline, _OCR_RECOGNITION_SECONDS,
    )
    if tsv.stat().st_size > _MAX_LAYOUT_BYTES:
        raise KnowledgeParsingError("截图 OCR 超出布局限额")
    return tsv.read_text(encoding="utf-8")


def _ocr_pdf_page(
    commands: _OcrCommands, source: Path, page: int, deadline: float, keep_image: bool = False,
) -> str:
    """渲染可见页面再识别，避免把未展示的图片资源编入索引。"""
    image = source.parent / "page.png"
    try:
        image = _render_pdf_page(commands, source, page, deadline)
        if commands.figures:
            commands.figures.capture(f"page-{page}", image)
        return _recognize_image(commands, image, f"PDF 第 {page} 页", deadline)
    finally:
        if not commands.queue and not keep_image:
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


def _ocr_new_lines(recognized: str, original: str, *, preserve_rows: bool = False) -> list[str]:
    """只补充文字层没有的 OCR 行，轻微的标点与空格差异视为相同。"""
    native = re.sub(r"[\W_]+", "", normalize("NFKC", original).casefold())
    body = original.partition("\n")[2] if _PDF_MARGIN.fullmatch(original.partition("\n")[0].strip()) else original
    # 目录引导点易被识别为连续英文字母，仅消除标题相同且尾部仅有噪声和页码的行。
    titles = {
        re.sub(r"[\W_]+", "", normalize("NFKC", entry.text.split("\t")[0]).casefold())
        for group in _toc_groups(body) for entry in group if "\t" in entry.text
    }
    added: set[str] = set()
    lines: list[str] = []
    for line in recognized.splitlines():
        # 错列视觉表格仍需逐行核对。不能用去标点后的指纹移除分隔线、空行或同值记录。
        if preserve_rows and line.strip().startswith("|") and line.rstrip().endswith("|") and line.count("|") >= 2:
            lines.append(line)
            continue
        key = re.sub(r"[\W_]+", "", normalize("NFKC", line).casefold())
        if titles and re.sub(r"[a-z]*\d+$", "", key) in titles:
            continue
        if key and key not in native and key not in added:
            added.add(key)
            lines.append(line)
    return lines


def _pdf_margins(text: str, number: int, total: int, location: dict[str, object], titles: set[str]) -> str:
    """页码、总页数和首尾标题三者同时匹配才隐藏页边信息，原值保留供核对。"""
    if total < 2:
        return text
    first, _, rest = text.partition("\n")
    body, _, last = rest.rpartition("\n")
    footer = _PAGE_FOOTER.fullmatch(last.strip())
    if not body.strip() or not footer or (int(footer[2]), int(footer[3])) != (number, total):
        return text
    title = re.sub(r"[\s/]+", "", first)
    if not title or title != re.sub(r"[\s/]+", "", footer[1]):
        return text
    location.update(running_header=first.strip(), running_footer=last.strip())
    if title in titles:
        return body.strip()
    titles.add(title)
    return first.strip() + "\n" + body.strip()


def _pdf_chunks(
    content: bytes, ocr: _OcrCommands | None, visual_service_url: str | None,
) -> Iterator[_Part]:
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
        layout_remaining = float(_LAYOUT_DOCUMENT_SECONDS)
        titles: set[str] = set()
        for number, page in enumerate(reader.pages, 1):
            regions = None
            if ocr and (ocr.queue or ocr.layout_enabled) and not page.rotation:
                crop = page.cropbox
                regions = PdfBounds((float(crop.left), float(crop.bottom), float(crop.right), float(crop.top)))
            raw = page.extract_text(visitor_operand_before=regions.visit if regions else None)
            text = raw.replace("\x00", "").strip()
            location: dict[str, object] = {"kind": "pdf", "page": number}
            text = _pdf_margins(text, number, len(reader.pages), location, titles)
            sections = resume_sections(page, text)
            layout = None
            if ocr and ocr.layout_enabled and text and not page.rotation and layout_remaining > 0:
                if source is None:
                    directory = resources.enter_context(TemporaryDirectory(prefix="knowledge-ocr-"))
                    source = Path(directory) / "document.pdf"
                    source.write_bytes(content)
                # 可选的版面提取不能挤占本地 OCR 预算。
                started = monotonic()
                layout = _page_layout(source, number, ocr, started + layout_remaining)
                elapsed = monotonic() - started
                layout_remaining -= elapsed
                if deadline:
                    deadline += elapsed
                if layout and not sections and not _PDF_MARGIN.fullmatch(text.splitlines()[0].strip()):
                    text = layout.order(text)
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
                yield from _located(_pdf_sections(text, location, sections), layout)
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
            if not deadline:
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
            screens = bool(
                regions and len(regions.regions) >= 2 and ocr.layout_enabled and ocr.screen_remaining > 0
                and (scan or _PDF_MARGIN.fullmatch(text)) and (not ocr.runtime or ocr.runtime.policy.mode != "deep")
            )
            recognized = ("\n".join(c.text for c in visual_chunks) if visual_chunks
                          else _ocr_pdf_page(ocr, source, number, deadline, screens))
            supplement = dict(location)
            if ocr.figures:
                supplement["figure_id"] = f"page-{number}"
                body_lines = [line.strip() for line in text.splitlines()
                              if line.strip() and not _PDF_MARGIN.fullmatch(line.strip())]
                if body_lines and not scan:
                    supplement["image_context"] = " ".join(body_lines)[:_MAX_CONTEXT_CHARS]
            ticket = None
            panels: list[ParsedKnowledgeChunk] = []
            boxes: Sequence[RelativeBox] = []
            if (ocr.queue or screens) and not visual_chunks:
                image = source.parent / "page.png"
                try:
                    if screens and regions and ocr.layout:
                        boxes = parallel_images(regions.regions, ocr.layout.words, has_footer=not scan)
                        # 分区补读使用独立的小额时间预算，不能挤占后续页面的整页识别时间。
                        remaining = ocr.screen_remaining
                        panels = _screen_chunks(ocr, image, number, boxes, deadline, recognized)
                        deadline += remaining - ocr.screen_remaining
                    if panels and ocr.queue and ocr.queue.runtime.policy.mode == "precise":
                        # 同页手机截图的字段可能同名，复核时只给模型单个画面。
                        for index, rect in enumerate(boxes, 1):
                            local_rows = _screen_rows_for_panel(panels, index)
                            if local_rows:
                                ocr.queue.add(f"page-{number}-screen-{index}", image,
                                              "\n".join(row.text for row in local_rows), True, text, [rect])
                    elif ocr.queue and not panels:
                        ticket = ocr.queue.add(f"page-{number}", image, recognized, not scan, text,
                                               regions.regions if regions and not scan else None)
                finally:
                    image.unlink(missing_ok=True)
            candidate = not ocr.queue and ocr.runtime and ocr.runtime.choose(recognized, not scan, text)
            if candidate and ocr.allowance >= _SMART_VISUAL_SECONDS:
                ocr.fallback.add("budget")
            elif candidate and ocr.runtime:
                image = _render_pdf_page(ocr, source, number, deadline)
                try:
                    if ocr.figures:
                        ocr.figures.capture(f"page-{number}", image)
                    spent = ocr.allowance
                    result, name = _review_image(ocr, image, recognized, not scan, deadline, text)
                    deadline += ocr.allowance - spent
                finally:
                    image.unlink(missing_ok=True)
                if name:
                    reason = "deep" if ocr.runtime.policy.mode == "deep" else review_reason(recognized, text)
                    supplement = {**supplement, "review_reason": reason}
                    if not supplement.get("image_context") and result.text.strip():
                        supplement["image_excerpt"] = result.text.strip().splitlines()[0][:_MAX_CONTEXT_CHARS]
                    yield from _descriptions(result, supplement, name)
                    if result.text.strip():
                        visual_chunks = []
                        recognized = result.text
                        supplement = {**supplement, "visual_model": name, "ocr_source": "vision"}
                    elif not recognized and scan:
                        continue
            if visual_chunks:
                if not scan:
                    yield from _located(_pdf_sections(text, location, sections), layout)
                yield from visual_chunks
                continue
            local: Iterator[ParsedKnowledgeChunk]
            if panels and supplement.get("ocr_source") != "vision":
                if ocr.figures and not ticket:
                    ocr.figures.discard(f"page-{number}")
                if ocr.queue and ocr.queue.runtime.policy.mode == "precise":
                    for index in range(1, len(boxes) + 1):
                        rows = _screen_rows_for_panel(panels, index)
                        review = ocr.queue.items.get(f"page-{number}-screen-{index}")
                        if rows and review:
                            origin = dict(cast(dict[str, object], rows[0].positions[0]))
                            origin.pop("screen_icons", None)
                            yield _ReviewSlot(review, origin, rows)
                        else:
                            yield from rows
                    continue
                local = iter(panels)
            elif scan:
                if not recognized and not ticket:
                    raise KnowledgeParsingError(f"PDF 第 {number} 页 OCR 未识别到正文")
                local = _located(_pdf_sections(recognized, {**supplement, "ocr": True}), ocr.layout)
            else:
                # 仅有版权行的图片页在识别成功后无需单独索引版权行。
                if recognized.strip() and _PDF_MARGIN.fullmatch(text):
                    supplement["running_header"] = text
                else:
                    yield from _located(_pdf_sections(text, location, sections), layout)
                local = _located(_pack_spans(
                    _prose_spans(_ocr_new_lines(recognized, text)), {"ocr_source": "image", **supplement, "ocr": True},
                ), ocr.layout)
            if ticket:
                yield _ReviewSlot(ticket, supplement, list(local), text if not scan else "")
            else:
                yield from local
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


_MAX_GRID_COLUMNS = 64
_MAX_GRID_CELLS = 512


def _table_chunks(table: Element, location: dict[str, object], context: str) -> Iterator[ParsedKnowledgeChunk]:
    """仅完整物理行附加布局，长行切片仍以实际片段为准。"""
    rows = table.findall(_WORD_NS + "tr")
    merged = any(item.tag in {_WORD_NS + "gridSpan", _WORD_NS + "vMerge"} for item in table.iter())
    for chunk in _pack_spans(_word_table_rows(table), location, range_key="row", context=context):
        if merged:
            pos = cast(dict[str, object], chunk.positions[0])
            start, end = int(str(pos["row_start"])), int(str(pos["row_end"]))
            cells = _merged_cells(rows[start - 1:end], chunk.text)
            if cells:
                pos["cells"] = cells
        yield chunk


def _merged_cells(rows: list[Element], text: str) -> list[list[object]]:
    """按网格列延续纵向合并，跨块时不引入上一块的文字。"""
    active: dict[tuple[int, int], int] = {}
    cells: list[list[object]] = []
    lines = []
    for number, row in enumerate(rows, 1):
        if row.find(f"{_WORD_NS}trPr/{_WORD_NS}gridBefore") is not None:
            return []
        column = 1
        following = {}
        values = []
        for cell in row.findall(_WORD_NS + "tc"):
            span = cell.find(f"{_WORD_NS}tcPr/{_WORD_NS}gridSpan")
            merge = cell.find(f"{_WORD_NS}tcPr/{_WORD_NS}vMerge")
            raw = span.get(_WORD_NS + "val", "1") if span is not None else "1"
            if not re.fullmatch(r"[1-9]\d?", raw) or column + int(raw) - 1 > _MAX_GRID_COLUMNS:
                return []
            width = int(raw)
            value = "；".join(filter(None, map(_word_text, cell.iter(_WORD_NS + "p")))).replace("\n", "；")
            values.append(value)
            key = (column, width)
            if merge is not None and merge.get(_WORD_NS + "val", "continue") == "continue" and not value:
                if key not in active:
                    return []
                index = active[key]
                cells[index][2] = number - cast(int, cells[index][0]) + 1
                following[key] = index
            else:
                if merge is not None:
                    following[key] = len(cells)
                cells.append([number, column, 1, width, value])
                if len(cells) > _MAX_GRID_CELLS:
                    return []
            column += width
        lines.append(" | ".join(values).strip())
        active = following
    body = "\n".join(lines)
    return cells if text == body or text.partition("\n")[2] == body else []


def _word_table_rows(table: Element) -> Iterator[_Span]:
    """按物理表行记录单元格，避免把表格段落计作正文段落。"""
    for number, row in enumerate(table.findall(_WORD_NS + "tr"), 1):
        cells = [
            "\n".join(filter(None, map(_word_text, cell.iter(_WORD_NS + "p"))))
            for cell in row.findall(_WORD_NS + "tc")
        ]
        if any(cells):
            # 行分隔只用于物理行，单元格内部的多个段落保留为行内分隔。
            yield _Span(number, number, " | ".join(cell.replace("\n", "；") for cell in cells))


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


def _docx_chunks(archive: ZipFile, ocr: _OcrCommands | None = None) -> Iterator[_Part]:
    """按阅读顺序提取结构文本，并将插图内容归到所在段落或表格。"""
    with ExitStack() as resources:
        yield from _docx_body_chunks(archive, ocr, resources)


def _docx_body_chunks(
    archive: ZipFile, ocr: _OcrCommands | None, resources: ExitStack,
) -> Iterator[_Part]:
    """按原件顺序生成章节、正文段落和表格行，避免虚构 Word 页码。"""
    body = _read_xml(archive, "word/document.xml").find(_WORD_NS + "body")
    if body is None:
        raise KnowledgeParsingError("DOCX 缺少正文部件")
    styles = _word_styles(archive)
    headings: list[tuple[int, str]] = []
    section = ""
    pending: list[_Span] = []
    paragraph = table = 0
    heading_paragraph: int | None = None
    targets: dict[str, str] | None = None
    image_cache: dict[tuple[str, tuple[int, ...]], str] = {}
    reviews: dict[tuple[str, tuple[int, ...]], tuple[Transcription, str]] = {}
    image_file: Path | None = None
    deadline = 0.0

    def paragraphs() -> Iterator[ParsedKnowledgeChunk]:
        """保留段落序号和小节定位，按阅读顺序输出表格前的正文。"""
        location = {"kind": "docx", **({"section": section} if section else {})}
        return _pack_spans(
            pending, location, range_key="paragraph", context=f"章节：{section}" if section else "",
            heading_paragraph=heading_paragraph,
        )

    def images(block: Element, location: Mapping[str, object], label: str) -> Iterator[_Part]:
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
            figure_id = f"word-{key[0]}-{crop}"
            caption = pending[-1].text[:_MAX_CONTEXT_CHARS] if pending and not location.get("table") else ""
            hint = " / ".join(dict.fromkeys(filter(None, (section, caption))))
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
                    if ocr.figures and image_file.exists():
                        ocr.figures.capture(figure_id, image_file)
                    image_cache[key] = (
                        _recognize_image(ocr, image_file, image_label, deadline) if image_file.exists() else ""
                    )
                    if ocr.queue and image_file.exists():
                        ocr.queue.add(figure_id, image_file, image_cache[key], True, hint)
                    elif ocr.runtime and image_file.exists():
                        spent = ocr.allowance
                        reviews[key] = _review_image(ocr, image_file, image_cache[key], True, deadline, hint)
                        deadline += ocr.allowance - spent
                finally:
                    image_file.unlink(missing_ok=True)
            origin: dict[str, object] = {**location, "image": index}
            if ocr.figures:
                origin["figure_id"] = figure_id
                if caption:
                    origin["image_context"] = caption
            image_location = {**origin, "ocr": True, "ocr_source": "image"}
            text = image_cache[key]
            if ocr.queue and (ticket := ocr.queue.items.get(figure_id)):
                context = f"章节：{section}，图片文字" if section else "图片文字"
                local = list(_pack_spans(_prose_spans(text.splitlines()), image_location, context=context))
                yield _ReviewSlot(ticket, origin, local)
                continue
            if key in reviews:
                result, name = reviews[key]
                reason = "deep" if ocr.runtime and ocr.runtime.policy.mode == "deep" else review_reason(text, hint)
                yield from _descriptions(result, {**origin, "review_reason": reason}, name)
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
            yield from _table_chunks(block, location, context)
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
                heading_paragraph = paragraph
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


def preview_word_blocks(content: bytes) -> list[dict[str, object]]:
    """只为已通过格式与容量校验的试解析文件生成原文段落，沿用入库序号。"""
    source: list[dict[str, object]] = []
    paragraph = table = 0
    with ZipFile(BytesIO(content)) as archive:
        body = _read_xml(archive, "word/document.xml").find(_WORD_NS + "body")
        if body is None:
            return []
        for block in _word_blocks(body):
            if block.tag == _WORD_NS + "tbl":
                table += 1
                rows = ["\t".join(" ".join(map(_word_text, cell.iter(_WORD_NS + "p")))
                                  for cell in row.findall(_WORD_NS + "tc"))
                        for row in block.findall(_WORD_NS + "tr")]
                source.append({"table": table, "text": "\n".join(rows)})
            else:
                paragraph += 1
                source.append({"paragraph": paragraph, "text": _word_text(block)})
    return source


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
) -> Generator[_Part]:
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



def _table_reading(
    rows: list[list[str]], position: dict[str, object], prefix: str,
) -> Iterator[ParsedKnowledgeChunk]:
    """按整行切分 Markdown，每个子块重复列名，超长行退回逐字段文本。"""
    header = "| " + " | ".join(rows[0]) + " |"
    separator = "|" + "---|" * len(rows[0])
    label = f"{prefix[:_MAX_CONTEXT_CHARS]}\n" if prefix else ""
    heading = label + header + "\n" + separator
    limit = _chunk_characters.get()
    size = len(heading)
    body: list[str] = []
    first = 1

    def table_chunk() -> ParsedKnowledgeChunk:
        """只将通过校验的完整表行交给阅读版绘制。"""
        return ParsedKnowledgeChunk(heading + "\n" + "\n".join(body), [{
            **position, "layout_type": "image_table", "image_row_start": first,
            "image_row_end": first + len(body) - 1,
        }])

    for number, cells in enumerate(rows[1:], 1):
        line = "| " + " | ".join(cells) + " |"
        if body and size + len(line) + 1 > limit:
            yield table_chunk()
            size = len(heading)
            body.clear()
        if len(heading) + len(line) + 1 > limit:
            fields = [f"{title or i}：{value}" for i, (title, value) in enumerate(zip(rows[0], cells, strict=True), 1)]
            yield from _pack_spans(_prose_spans(fields), {**position, "image_row_start": number,
                                                          "image_row_end": number}, context=prefix)
            continue
        if not body:
            first = number
        body.append(line)
        size += len(line) + 1
    if body:
        yield table_chunk()


def _region_position(
    ticket: Ticket, origin: dict[str, object], region: tuple[int, int, int, int], size: tuple[int, int],
) -> dict[str, object]:
    """把局部坐标还原到物理页，分区不沿用整页开头可能无关的文字。"""
    pos = dict(origin)
    if pos.get("kind") == "pdf":
        pos.pop("image_context", None)
        x, y, r, b = ticket.box or (0.0, 0.0, 1.0, 1.0)
        left, top, right, bottom = region
        width, height = size
        pos.update(coordinate_system="page_ratio", boxes=[[
            x + left / width * (r - x), y + top / height * (b - y),
            x + right / width * (r - x), y + bottom / height * (b - y),
        ]])
    return pos


def _panel_reading(ticket: Ticket, origin: dict[str, object]) -> Iterator[ParsedKnowledgeChunk]:
    """节点转录和连接推断单独索引，分区坐标只指向对应原图区域。"""
    with Image.open(ticket.path) as image:
        size = image.size
    for index, (nodes, panel) in enumerate(zip(ticket.nodes, ticket.panels, strict=True), 1):
        pos = _region_position(ticket, origin, panel.box, size)
        pos.update(figure_type="flowchart", figure_part=index, figure_parts=len(ticket.nodes))
        if "figure_id" in pos:
            pos["figure_id"] = f"{ticket.key}-part-{index}"
        annotation = ticket.annotations[index - 1] if ticket.annotations else ""
        context = f"分图 {index}"
        text = "节点：" + "、".join(nodes)
        if annotation:
            text += "\n标注：" + annotation
        yield from _pack_spans(_prose_spans(text.splitlines()), {**pos, "ocr": True, "ocr_source": "vision"},
                               context=context)
        if panel.edges:
            # 同名框仍是不同节点；序号只在当前分区中有效。
            labels = [f"{node}（框 {i}）" if nodes.count(node) > 1 else node for i, node in enumerate(nodes, 1)]
            lines = [f"{labels[a]} → {labels[b]}" for a, b in panel.edges]
            yield from _pack_spans(_prose_spans(lines), {**pos, "generated": True, "layout_type": "flow_edges"},
                                   context=f"{context} · 连线解读")


def _reviewed_chunks(slot: _ReviewSlot) -> Iterator[ParsedKnowledgeChunk]:
    """保留原生正文，转录未提供新增文字时保留已有 OCR。"""
    ticket = slot.ticket
    if not ticket.model:
        if not slot.local and not ticket.mixed:
            raise KnowledgeParsingError(f"PDF 第 {slot.origin['page']} 页 OCR 未识别到正文")
        yield from slot.local
        return
    origin = {**slot.origin, "review_reason": ticket.reason or "precise", "visual_model": ticket.model}
    if ticket.box:
        origin.update(coordinate_system="page_ratio", boxes=[list(ticket.box)])
    if ticket.nodes:
        yield from _panel_reading(ticket, origin)
        return
    position = {**origin, "ocr": True, "ocr_source": "vision"}
    if ticket.fragments:
        with Image.open(ticket.path) as image:
            size = image.size
        for index, (box, words) in enumerate(zip(ticket.marks, ticket.fragments, strict=True), 1):
            if not words:
                continue
            pos = _region_position(ticket, position, box, size)
            pos.update(layout_type="highlight", highlight_index=index, highlight_count=len(ticket.marks))
            if "figure_id" in pos:
                pos["figure_id"] = f"{ticket.key}-mark-{index}"
            yield ParsedKnowledgeChunk(words, [pos])
        # 框外局部没有交给模型，不能用摘录替换原 OCR。
        yield from slot.local
        return
    prefix = ""
    if origin.get("kind") == "docx":
        prefix = f"章节：{origin['section']}，图片文字" if origin.get("section") else "图片文字"
    if ticket.table:
        yield from _table_reading(ticket.table, {**position, "table_source": "grid"}, prefix)
        return
    result = ticket.result
    if position.get("layout_type") == "image_panel":
        position.update(screen_evidence("\n".join(c.text for c in slot.local), result.text))
    yield from _descriptions(result, origin, ticket.model)
    if result.figure_type != "other":
        position["figure_type"] = result.figure_type
    raw = result.text.splitlines()
    offset = 0
    if ticket.allow_tables:
        # 表格先于逐行去重处理，重复的合法数据行与 Markdown 分隔行都不可丢掉。
        for start, end, cells in markdown_tables(raw):
            before = raw[offset:start]
            if slot.original:
                before = _ocr_new_lines("\n".join(before), slot.original, preserve_rows=True)
            yield from _pack_spans(_prose_spans(before), position, context=prefix)
            yield from _table_reading(cells, {**position, "table_source": "markdown"}, prefix)
            offset = end
    lines = raw[offset:]
    if slot.original:
        lines = _ocr_new_lines("\n".join(lines), slot.original, preserve_rows=True)
    if not any(line.strip() for line in lines):
        if offset:
            return
        if not slot.local and not ticket.mixed:
            raise KnowledgeParsingError(f"PDF 第 {slot.origin['page']} 页 OCR 未识别到正文")
        yield from slot.local
    elif not ticket.mixed and not offset and result.figure_type != "architecture":
        yield from _pdf_sections(result.text, position)
    elif result.figure_type == "architecture":
        # 整行保留组件名和接口名，只有单行自身超限才需要按字符重叠。
        yield from _pack_spans((_Span(i, i, line) for i, line in enumerate(lines, 1)), position, context=prefix)
    else:
        yield from _pack_spans(_prose_spans(lines), position, context=prefix)


def _ordered_chunks(source: Iterable[_Part], ocr: _OcrCommands | None) -> Iterator[ParsedKnowledgeChunk]:
    """分两阶段调度智能模式，本地提取先结束，视觉复核后按原位置展开。"""
    pending: list[_Part] = []
    count = 0
    for part in source:
        if not ocr or not ocr.queue:
            assert isinstance(part, ParsedKnowledgeChunk)
            yield part
            continue
        count += max(1, len(part.local)) if isinstance(part, _ReviewSlot) else 1
        if count > _MAX_CHUNKS:
            raise KnowledgeParsingError(f"文件超过 {_MAX_CHUNKS} 个片段的解析上限，请拆分后上传")
        pending.append(part)
    if ocr and ocr.queue:
        _run_reviews(ocr, ocr.queue)
    for part in pending:
        if isinstance(part, _ReviewSlot):
            yield from _reviewed_chunks(part)
        else:
            yield part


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
    reviews: ReviewSession | None = None,
    chunk_options: ChunkOptions | None = None,
) -> list[ParsedKnowledgeChunk]:
    """从知识库原件生成文本及真实位置，遇到解析缺口时终止本次构建。

    Args:
        filename: 原件文件名，用于确定解析格式。
        reviews: 精细模式断点，只在当前原件和任务租约内有效。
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
        ocr = _OcrCommands(pdftoppm_command, tesseract_command, ocr_language, image_runtime,
                           layout_enabled=structured)
    if extension == ".docx" and tesseract_command:
        if not re.fullmatch(r"\w+(?:\+\w+)*", ocr_language):
            raise KnowledgeParsingError("Word OCR 需要有效的语言配置")
        ocr = _OcrCommands("", tesseract_command, ocr_language, image_runtime)
    if not 256 <= max_chunk_characters <= 2048 or not 0 <= long_span_overlap_characters <= 128:
        raise KnowledgeParsingError("无效的原生分块配置")
    # 解析在线程中运行；ContextVar 使不同知识库的分块配置不会相互串用。
    chunk_token = _chunk_characters.set(max_chunk_characters)
    options_token = _options.set(chunk_options)
    overlap_token = _overlap_characters.set(long_span_overlap_characters)
    chunks: list[ParsedKnowledgeChunk] = []
    if structured and ocr:
        ocr.figures = FigureStore()
    source = _document_chunks(extension, content, ocr, visual_service_url)
    resources = ExitStack()
    try:
        if ocr and image_runtime and image_runtime.policy.mode in {"smart", "custom", "precise"}:
            if reviews is not None:
                ocr.reviews = reviews
            directory = resources.enter_context(TemporaryDirectory(prefix="knowledge-review-"))
            ocr.queue = ReviewQueue(Path(directory), image_runtime)
        for chunk in _ordered_chunks(source, ocr):
            if len(chunks) >= _MAX_CHUNKS:
                raise KnowledgeParsingError(f"文件超过 {_MAX_CHUNKS} 个片段的解析上限，请拆分后上传")
            if ocr and ocr.figures and chunk.positions and isinstance(chunk.positions[0], dict):
                position = chunk.positions[0]
                figure = position.get("figure_id")
                if figure and (jpeg := ocr.figures.previews.pop(figure, None)):
                    position["figure_jpeg"] = jpeg
                    position["has_figure"] = True
            chunks.append(chunk)
    except KnowledgeParsingError:
        raise
    except (
        OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, SyntaxError, RuntimeError,
        csv.Error, PyPdfError, BadZipFile, ParseError, DefusedXmlException, InvalidFileException,
    ) as exc:
        raise KnowledgeParsingError(f"文件内容无法读取或与 {extension or '文件扩展名'} 格式不符") from exc
    finally:
        resources.close()
        source.close()
        _chunk_characters.reset(chunk_token)
        _options.reset(options_token)
        _overlap_characters.reset(overlap_token)
    if not chunks:
        raise KnowledgeParsingError("文件没有可用于建立索引的正文")
    if ocr and image_runtime and image_runtime.auth_warning and isinstance(chunks[0].positions[0], dict):
        ocr.fallback.add("vision")
        chunks[0].positions[0]["visual_warning"] = image_runtime.auth_warning
    if ocr and ocr.queue and isinstance(chunks[0].positions[0], dict):
        total = sum(bool(t.size) for t in ocr.queue.items.values()) + ocr.queue.skipped
        if total:
            successful = sum(bool(t.model) for t in ocr.queue.items.values())
            chunks[0].positions[0]["visual_review"] = {
                "candidates": total, "completed": successful, "budget_reached": "budget" in ocr.fallback,
                "focused": sum(bool(t.fragments and t.model) for t in ocr.queue.items.values()),
                **({"reused": ocr.reviews.reused, "retries": ocr.reviews.retries, "failed": ocr.reviews.failed,
                    "skipped": ocr.queue.skipped + ocr.reviews.stopped}
                   if ocr.queue.runtime.policy.mode == "precise" else {}),
            }
    if ocr and ocr.fallback and chunks[0].positions and isinstance(chunks[0].positions[0], dict):
        chunks[0].positions[0]["visual_fallback"] = True
    if chunk_options:
        apply_strategy(chunks, chunk_options)
    return structure_chunks(chunks, parent_limit) if structured and extension in {".pdf", ".docx"} else chunks
