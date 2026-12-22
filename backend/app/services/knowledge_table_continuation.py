"""基于物理页面与 TSR 网格关联跨页表格，保留逐页引用。"""

from dataclasses import dataclass
from typing import Any
from unicodedata import normalize

from app.services.knowledge_ir import DocumentBlock, DocumentIR

_PAGE_BOTTOM = 0.87
_PAGE_TOP = 0.20
_COLUMN_TOLERANCE = 0.025


def _normalized(rows: list[list[str]]) -> tuple[tuple[str, ...], ...]:
    """排版空白可忽略，实际列名、顺序和数量必须一致。"""
    return tuple(tuple("".join(normalize("NFKC", cell).split()) for cell in row) for row in rows)


@dataclass
class _Segment:
    """一页内的完整网格及已确认的逻辑表上下文。"""

    position: dict[str, Any]
    rows: list[list[str]]
    header: list[list[str]]
    body: list[list[str]]
    columns: list[float]
    bounds: list[float]
    page: int
    logical_id: str
    offset: int
    header_confirmed: bool

    @property
    def last_row(self) -> int:
        """逻辑表最后一行的序号。"""
        return self.offset + len(self.body)


def _segment(block: DocumentBlock, index: int) -> _Segment | None:
    """只接受来源明确的完整 PDF 网格，避免把正文误认作续表。"""
    if not block.table_rows or not block.positions:
        return None
    pos = block.positions[0]
    page, columns, boxes = pos.get("page"), pos.get("table_columns"), pos.get("boxes")
    count = pos.get("table_header_rows")
    rows = block.table_rows
    if (pos.get("table_source") != "deepdoc" or pos.get("kind") != "pdf" or not isinstance(page, int)
            or not isinstance(columns, list) or not columns or not isinstance(count, int)
            or not 0 <= count < len(rows) or not isinstance(boxes, list) or len(boxes) != 1
            or len(boxes[0]) != 4 or any(len(row) != len(columns) for row in rows)):
        return None
    return _Segment(pos, rows, rows[:count], rows[count:], columns, boxes[0], page,
                    f"pdf-table-{page}-{index + 1}", 0, count > 0)


def _continues(previous: _Segment, current: _Segment) -> bool:
    """连续页、页边、列位置及表头同时满足时才确认延续。"""
    if (current.page != previous.page + 1 or previous.bounds[3] < _PAGE_BOTTOM
            or current.bounds[1] > _PAGE_TOP or not previous.header
            or len(previous.columns) != len(current.columns)
            or any(abs(a - b) > _COLUMN_TOLERANCE for a, b in zip(previous.columns, current.columns, strict=True))):
        return False
    if current.header:
        return _normalized(current.header) == _normalized(previous.header)
    if len(current.rows) > len(previous.header) and _normalized(current.rows[:len(previous.header)]) == _normalized(
        previous.header
    ):
        return True
    # 无重复表头的续页还需更加靠近物理页边，避免连接普通同列宽的表格。
    return previous.header_confirmed and previous.bounds[3] >= 0.92 and current.bounds[1] <= 0.12


def _complementary(previous: _Segment, current: _Segment) -> bool:
    """仅互补且紧贴分页的两行关联同一逻辑行，冲突的同列内容保留独立行。"""
    left, right = previous.body[-1], current.body[0]
    return (previous.bounds[3] >= 0.92 and current.bounds[1] <= 0.12 and not current.header
            and bool(left[0].strip()) and not right[0].strip()
            and any(value.strip() for value in right[1:])
            and all(not (a.strip() and b.strip()) for a, b in zip(left, right, strict=True)))


def link_pdf_tables(document: DocumentIR) -> None:
    """关联相邻网格并补充逻辑行号，原始表格数据与物理框始终保留。"""
    previous: _Segment | None = None
    for index, block in enumerate(document.blocks):
        current = _segment(block, index)
        if current is None:
            previous = None
            continue
        pos = current.position
        if previous and _continues(previous, current):
            if (not current.header and len(current.rows) > len(previous.header)
                    and _normalized(current.rows[:len(previous.header)]) == _normalized(previous.header)):
                current.header = current.rows[:len(previous.header)]
                current.body = current.rows[len(previous.header):]
                current.header_confirmed = True
            same_row = _complementary(previous, current)
            current.logical_id = previous.logical_id
            current.offset = previous.last_row - int(same_row)
            pos["table_continued_from"] = previous.page
            pos["table_header_inherited"] = not current.header
            if not current.header:
                current.header = previous.header
                current.header_confirmed = previous.header_confirmed
            if same_row:
                pos["table_row_continuation"] = True
                pos["table_previous_row"] = previous.body[-1]
        # 无可靠表头且无法连接时，仍以本页首行展示原文，避免丢失完整数据。
        if not current.header:
            current.header = current.rows[:1]
            current.body = current.rows[1:]
        if not current.body:
            previous = None
            continue
        pos.update(logical_table_id=current.logical_id, logical_row_offset=current.offset,
                   table_render_headers=current.header,
                   table_physical_header_rows=len(current.rows) - len(current.body))
        previous = current
