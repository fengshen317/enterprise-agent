"""在已渲染的可见区域内检测规则表格和独立流程图，不解码 PDF 隐藏资源。"""

import re
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from math import isfinite
from statistics import median
from typing import NamedTuple

from PIL import Image, ImageChops

Box = tuple[int, int, int, int]
RelativeBox = tuple[float, float, float, float]
_MIN_FIGURE_AREA = 0.035
_MAX_REGIONS = 32
_MIN_GRID_COLS = 2
_MAX_GRID_COLS = 16
_MAX_GRID_ROWS = 48
_MAX_STROKES = 160
_MAX_NODES = 36
_MIN_NODE_WIDTH = 44
_MIN_NODE_HEIGHT = 12
_MAX_PANELS = 9
_RULE_LEVEL = 216
_INK_LEVEL = 200


@dataclass
class PdfBounds:
    """记录正向图片在裁剪框内的位置，仅用于从渲染图裁出像素。"""

    crop: RelativeBox
    regions: list[RelativeBox] = field(default_factory=list)

    small: list[RelativeBox] = field(default_factory=list)

    def visit(self, operator: bytes, args: object, cm: Sequence[float], tm: object) -> None:
        """旋转、倾斜、退化和页外矩阵不能可靠用于定位。"""
        if operator != b"Do" or len(self.regions) >= _MAX_REGIONS or len(cm) != 6:
            return
        w, skew, tilt, h, x, y = cm
        left, bottom, right, top = self.crop
        if (skew or tilt or w <= 0 or h <= 0 or right <= left or top <= bottom
                or not all(map(isfinite, (*cm, *self.crop)))):
            return
        x1, x2 = (x - left) / (right - left), (x + w - left) / (right - left)
        y1, y2 = (top - y - h) / (top - bottom), (top - y) / (top - bottom)
        if not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1):
            return
        box = (x1, y1, x2, y2)
        if (x2 - x1) * (y2 - y1) < _MIN_FIGURE_AREA:
            if len(self.small) < _MAX_REGIONS and box not in self.small:
                self.small.append(box)
            return
        if box not in self.regions:
            self.regions.append(box)


class Grid(NamedTuple):
    """可靠相交的横线与纵线围出的行列。"""

    box: Box
    rows: int
    columns: int
    blank: tuple[tuple[int, int], ...] = ()


class Panel(NamedTuple):
    """独立分区的坐标、节点框和区内实测箭头，序号从零开始。"""

    box: Box
    nodes: list[Box]
    edges: list[tuple[int, int]]


def _mask(image: Image.Image, level: int) -> Image.Image:
    """将扫描灰线转成前景，投影和线段检测共用。"""
    return image.convert("L").point([255] * level + [0] * (256 - level))


def _strokes(mask: Image.Image, length: int) -> Iterator[tuple[int, int, int]]:
    """逐行匹配连续像素，合并粗线，不允许跨扫描行。"""
    pixels = mask.tobytes()
    pattern = re.compile(rb"\xff{%d,}" % max(1, length))
    previous: set[tuple[int, int]] = set()
    count = 0
    for y in range(mask.height):
        row = pixels[y * mask.width:(y + 1) * mask.width]
        current: set[tuple[int, int]] = set()
        for match in pattern.finditer(row):
            a, b = match.start(), match.end() - 1
            if not any(abs(a - x) <= 3 and abs(b - z) <= 3 for x, z in previous):
                yield y, a, b
                count += 1
                if count >= _MAX_STROKES:
                    return
            current.add((a, b))
        previous = current


_CELL_INSET = 3
_MIN_WHITE = 240
_MIN_CONTROL = 200
_MIN_FRAME_COVER = 0.85


def _empty_cell(cell: Image.Image) -> bool:
    """仅擦除亮色空白或仅有浅色外框的格子，避免抹掉勾选图标、浅色文字和省略号。"""
    if min(cell.tobytes()) < _MIN_CONTROL:
        return False
    ink = _mask(cell, _MIN_WHITE)
    bounds = ink.getbbox()
    if not bounds:
        return True
    left, top, right, bottom = bounds
    width, height = right - left, bottom - top
    if width < cell.width * 0.5 or height < cell.height * 0.35 or min(width, height) <= _CELL_INSET * 2:
        return False
    for y in (top, bottom - 1):
        if sum(ink.crop((left, y, right, y + 1)).getprojection()[0]) < width * _MIN_FRAME_COVER:
            return False
    for x in (left, right - 1):
        if sum(ink.crop((x, top, x + 1, bottom)).getprojection()[1]) < height * _MIN_FRAME_COVER:
            return False
    inner = (left + _CELL_INSET, top + _CELL_INSET, right - _CELL_INSET, bottom - _CELL_INSET)
    return not ink.crop(inner).getbbox()


def detect_grid_geometry(image: Image.Image) -> tuple[Grid, list[int], list[int]] | None:
    """至少一组完整交叉线才允许按表格请求，排除侧栏标题和合并工具行。"""
    mask = _mask(image, _RULE_LEVEL)
    horizontal = list(_strokes(mask, max(80, mask.width // 2)))
    if len(horizontal) < 4:
        return None
    vertical = list(_strokes(mask.transpose(Image.Transpose.TRANSPOSE), max(48, mask.height // 4)))
    best = None
    columns: list[int] = []
    rows: list[int] = []
    for top, left, right in horizontal:
        xs = [(x, end) for x, start, end in vertical
              if left - 2 <= x <= right + 2 and abs(start - top) <= 3]
        if not _MIN_GRID_COLS < len(xs) <= _MAX_GRID_COLS + 1:
            continue
        if abs(xs[0][0] - left) > 3 or abs(xs[-1][0] - right) > 3:
            continue
        bottom = min(end for _, end in xs)
        ys = [y for y, a, b in horizontal if top <= y <= bottom + 2 and a <= left + 2 and b >= right - 2]
        if not 4 <= len(ys) <= _MAX_GRID_ROWS + 1 or abs(ys[-1] - bottom) > 3:
            continue
        if min(b - a for a, b in zip(ys, ys[1:], strict=False)) < _MIN_NODE_HEIGHT:
            continue
        if min(b[0] - a[0] for a, b in zip(xs, xs[1:], strict=False)) < _MIN_NODE_HEIGHT:
            continue
        grid = Grid((left, top, right + 1, ys[-1] + 1), len(ys) - 1, len(xs) - 1)
        if not best or grid.rows * grid.columns > best.rows * best.columns:
            best = grid
            columns, rows = [x for x, _ in xs], ys
    if not best:
        return None
    return best, columns, rows


def detect_grid(image: Image.Image) -> Grid | None:
    """识别规则网格及可确认的空白格。"""
    detected = detect_grid_geometry(image)
    if not detected:
        return None
    best, columns, rows = detected
    rgb = image.convert("RGB")
    blank = tuple(
        (row, column)
        for row, (y, bottom) in enumerate(zip(rows, rows[1:], strict=False))
        for column, (x, right) in enumerate(zip(columns, columns[1:], strict=False))
        if _empty_cell(rgb.crop((x + _CELL_INSET, y + _CELL_INSET, right - _CELL_INSET, bottom - _CELL_INSET)))
    )
    return best._replace(blank=blank)


_RED_CONTRAST = 75
_MAX_MARKS = 8
_MARK_WIDTH = 36
_MARK_HEIGHT = 21
_FRAME_TOLERANCE = 4
_FRAME_COVERAGE = 0.92


def marked_boxes(image: Image.Image) -> list[Box]:
    """多截图中仅检测重复的闭合红框，避免把下划线、实心按钮或任意红字当成复核范围。"""
    red, green, blue = image.convert("RGB").split()
    difference = ImageChops.subtract(red, ImageChops.lighter(green, blue))
    mask = difference.point([0] * (_RED_CONTRAST + 1) + [255] * (255 - _RED_CONTRAST))
    strokes = list(_strokes(mask, _MARK_WIDTH))
    boxes: list[Box] = []
    pad = _FRAME_TOLERANCE
    for index, (top, left, right) in enumerate(strokes):
        for bottom, start, end in strokes[index + 1:]:
            height = bottom - top
            if height < _MARK_HEIGHT or abs(start - left) > pad or abs(end - right) > pad:
                continue
            if any(min(right, r) > max(left, x) and min(bottom, b) > max(top, y) for x, y, r, b in boxes):
                continue
            if any(sum(mask.crop((x - pad, top, x + pad + 1, bottom)).getprojection()[1]) < height * _FRAME_COVERAGE
                   for x in (left, right)):
                continue
            boxes.append((left, top, right + 1, bottom + 1))
            if len(boxes) > _MAX_MARKS:
                return []
            break
    return boxes if len(boxes) >= 2 else []


def _node_boxes(mask: Image.Image) -> list[Box]:
    """相同宽高、四边闭合的扁框才作为节点，避免图例、批注和正文混入。"""
    strokes = list(_strokes(mask, max(_MIN_NODE_WIDTH, mask.width // 14)))
    boxes = []
    for index, (top, left, right) in enumerate(strokes):
        width = right - left
        if width > mask.width * 0.8:
            continue
        for bottom, a, b in strokes[index + 1:]:
            height = bottom - top
            if height > min(width * 0.5, 144):
                break
            if height < max(_MIN_NODE_HEIGHT, width * 0.14) or abs(a - left) > 4 or abs(b - right) > 4:
                continue
            if all(sum(mask.crop((x - 3, top, x + 4, bottom)).getprojection()[1]) >= height * 0.85
                   for x in (left, right)):
                boxes.append((min(left, a), top, max(right, b), bottom))
                break
    if not boxes:
        return []
    sizes = Counter((round((c - a) / 8), round((d - b) / 6)) for a, b, c, d in boxes)
    w, h = sizes.most_common(1)[0][0]
    return [(a, b, c, d) for a, b, c, d in boxes
            if abs(c - a - w * 8) <= w * 1.3 and abs(d - b - h * 6) <= h * 1.3]


def _gutter(mask: Image.Image, horizontal: bool, lo: int, hi: int) -> int | None:
    """只在两个节点组之间确实存在留白时切开，绝不穿过连接线。"""
    if hi <= lo:
        return None
    axis = mask.getprojection()[int(horizontal)]
    whitespace = "".join(str(value) for value in axis[lo:hi])
    minimum = max(6, len(axis) // 55)
    widest = max(re.finditer(f"0{{{minimum},}}", whitespace), key=lambda m: len(m[0]), default=None)
    return lo + (widest.start() + widest.end()) // 2 if widest else None


def _split(mask: Image.Image, box: Box, nodes: list[Box], *, horizontal: bool) -> list[tuple[Box, list[Box]]]:
    """从行到列递归分割，至少两个节点一组。"""
    i = int(horizontal)
    ordered = sorted(nodes, key=lambda n: n[i])
    for index in range(2, len(nodes) - 1):
        end = max(n[i + 2] for n in ordered[:index])
        start = ordered[index][i]
        if start - end < 6:
            continue
        x, y, r, b = box
        region = mask.crop((x + 3, y + 3, r - 3, b - 3))
        offset = box[i] + 3
        gap = _gutter(region, horizontal, end - offset, start - offset)
        if gap is None:
            continue
        mid = gap + offset
        first = (x, y, r, mid) if horizontal else (x, y, mid, b)
        rest = (x, mid, r, b) if horizontal else (mid, y, r, b)
        return [(first, sorted(ordered[:index], key=lambda n: (n[1], n[0]))),
                *_split(mask, rest, ordered[index:], horizontal=horizontal)]
    return [(box, sorted(nodes, key=lambda n: (n[1], n[0])))]


Point = tuple[int, int]
_DIRECTIONS = ((1, 0), (-1, 0), (0, 1), (0, -1))


def _port(node: Box, direction: Point) -> Point:
    """用框边中点作为连线搜索起点。"""
    a, b, c, d = node
    dx, dy = direction
    return ((a + c + dx * (c - a)) // 2, (b + d + dy * (d - b)) // 2)


def _arrow(mask: Image.Image, node: Box, direction: Point) -> Point | None:
    """箭尖靠近目标框，向外展开两翼且后方有线。单独的叉号没有中轴。"""
    dx, dy = direction
    x, y = _port(node, direction)
    height = node[3] - node[1]
    length = max(5, round(height * 0.20))
    margin = height if dy else length
    radius = max(margin, height // 2) + 2 * length + 2
    area = mask.crop((x - radius, y - radius, x + radius + 1, y + radius + 1))
    stride = area.width
    pixels = area.tobytes()
    forward, across = dx + dy * stride, dy + dx * stride
    center = radius * (stride + 1)
    for off in [*range(1, height // 2 + 1), *range(0, -length - 1, -1)]:
        for shift in range(-margin, margin + 1):
            tip = center + forward * off + across * shift
            if not pixels[tip] or any(pixels[tip + s * across] for s in (length // 2, -length // 2)):
                continue
            if off > length // 2 and all(pixels[tip - step * forward] for step in range(1, length // 2 + 1)):
                continue
            # 叉号和实心方块也可能出现尖角，但其后没有细长的箭杆。
            if not any(pixels[tip + step * forward]
                       and not pixels[tip + step * forward + across * (length // 2)]
                       and not pixels[tip + step * forward - across * (length // 2)]
                       for step in range(length + 1, 2 * length + 1)):
                continue
            # 忽略锯齿造成的一个像素偏差，但不把节点边框当作箭头。
            if sum(bool(pixels[tip + i * forward]) for i in range(length)) < length * 0.55:
                continue
            for sign in (-1, 1):
                hits = 0
                for step in range(2, length + 1):
                    wing = tip + forward * step + sign * across * round(step * 0.61)
                    hits += bool(pixels[wing] or pixels[wing + across] or pixels[wing - across])
                if hits < (length - 1) * 0.78 or pixels[tip + sign * across * round(length * 0.65)]:
                    break
            else:
                return x + dx * off + dy * shift, y + dy * off + dx * shift
    return None


def _trace(mask: Image.Image, start: Point, end: Point, tolerance: int) -> bool:
    """检查正交线段的投影，允许短虚线间隔，不跨越大段空白。"""
    a, b = start
    c, d = end
    horizontal = abs(c - a) >= abs(d - b)
    if horizontal:
        box = (min(a, c), b - tolerance, max(a, c) + 1, b + tolerance + 1)
    else:
        box = (a - tolerance, min(b, d), a + tolerance + 1, max(b, d) + 1)
    line = mask.crop(box).getprojection()[0 if horizontal else 1]
    if sum(line) < len(line) * 0.46:
        return False
    return "0" * max(7, tolerance * 5) not in "".join(map(str, line))


def _routes(mask: Image.Image, source: Box, tip: Point, direction: Point, box: Box) -> Iterator[list[Point]]:
    """仅尝试直达、单折和同侧回折，所有折线都要有对应的像素。"""
    x, y = tip
    dx, dy = direction
    height = source[3] - source[1]
    tolerance = max(2, height // 12)
    a, b = _port(source, (-dx, -dy))
    along = (a - x) * dx + (b - y) * dy
    cross = (a - x) * dy + (b - y) * dx
    if along > 0 and abs(cross) <= height // 2:
        yield [tip, (a, y) if dx else (x, b)]
    if abs(cross) < height:
        return
    side = -1 if cross > 0 else 1
    a, b = _port(source, (side * dy, side * dx))
    if (a - x) * dx + (b - y) * dy > height // 3:
        yield [tip, (a, y) if dx else (x, b), (a, b)]
    a, b = _port(source, direction)
    # 回折必须有明显平行干线，先筛掉干线不足的路径，避免逐像素遍历整张图。
    boundary = _port(box, direction)
    extent = (boundary[0] - x) * dx + (boundary[1] - y) * dy
    offset = (a - x) * dx + (b - y) * dy
    start = max(0, offset) + height // 4
    for i in range(start, min(extent, height * 3)):
        bend = (x + i * dx, y + i * dy)
        turn = (bend[0], b) if dx else (a, bend[1])
        if _trace(mask, bend, turn, tolerance):
            yield [tip, bend, turn, (a, b)]


def _edges(mask: Image.Image, box: Box, nodes: list[Box]) -> list[tuple[int, int]]:
    """由箭尖反向追迹，拒绝穿过其他框或有多个可能来源的连线。"""
    links = []
    for target, node in enumerate(nodes):
        tolerance = max(2, (node[3] - node[1]) // 12)
        for direction in _DIRECTIONS:
            tip = _arrow(mask, node, direction)
            if not tip:
                continue
            possible = set()
            for index, source in enumerate(nodes):
                if index == target:
                    continue
                for path in _routes(mask, source, tip, direction, box):
                    if not all(_trace(mask, p, q, tolerance) for p, q in zip(path, path[1:], strict=False)):
                        continue
                    if any(min(p[0], q[0]) < c + tolerance and max(p[0], q[0]) > a - tolerance
                           and min(p[1], q[1]) < d + tolerance and max(p[1], q[1]) > b - tolerance
                           for i, (a, b, c, d) in enumerate(nodes) if i not in (index, target)
                           for p, q in zip(path, path[1:], strict=False)):
                        continue
                    possible.add(index)
                    break
            if len(possible) == 1:
                links.append((possible.pop(), target))
    return sorted(set(links))


def flow_panels(image: Image.Image) -> list[Panel]:
    """识别带留白的多幅规则流程图，不对普通表格或任意布局推测顺序。"""
    mask = _mask(image, _INK_LEVEL)
    nodes = _node_boxes(mask)
    if not 4 <= len(nodes) <= _MAX_NODES:
        return []
    rows = _split(mask, (0, 0, *image.size), nodes, horizontal=True)
    groups = [part for box, row in rows for part in _split(mask, box, row, horizontal=False)]
    if not 2 <= len(groups) <= _MAX_PANELS or any(len(items) > 8 for _, items in groups):
        return []
    panels = [Panel(box, group, _edges(mask, box, group)) for box, group in groups]
    return panels if any(panel.edges for panel in panels) else []


_SCREEN_ALIGNMENT = 0.04
_MAX_SCREENS = 6
_MIN_CROSSINGS = 2
_SCREEN_CONFIDENCE = 60
_MIN_SCREEN_ROWS = 3
_MAX_SCREEN_LINES = 160
_MIN_SCREEN_SCALE = 1.5
_MAX_SCREEN_SCALE = 2.0
_SCREEN_TEXT_TARGET = 21
_MAX_ICON_SIDE = 96
_ICON_SATURATION = 128
_MIN_ICON_COVERAGE = 0.46


def parallel_images(
    boxes: Sequence[RelativeBox], words: Sequence[tuple[int, list[float]]], *, has_footer: bool = False,
) -> list[RelativeBox]:
    """仅在同排截图被整页 OCR 多次读成一行时才重读，防止拆散独立正文。"""
    if not 2 <= len(boxes) <= _MAX_SCREENS:
        return []
    rows: list[list[RelativeBox]] = []
    for box in sorted(boxes, key=lambda item: item[1]):
        if not rows or box[1] - rows[-1][0][1] > _SCREEN_ALIGNMENT:
            if rows and box[1] < max(other[3] for other in rows[-1]):
                return []
            rows.append([])
        rows[-1].append(box)
    for row in rows:
        row.sort()
        if (len(row) < 2 or max(b[3] for b in row) - min(b[3] for b in row) > _SCREEN_ALIGNMENT
                or any(a[2] > b[0] for a, b in zip(row, row[1:], strict=False))):
            return []
    lines: dict[RelativeBox, set[int]] = {box: set() for row in rows for box in row}
    for line, (x1, y1, x2, y2) in words:
        x, y = (x1 + x2) / 2, (y1 + y2) / 2
        for rect, hits in lines.items():
            if rect[0] <= x <= rect[2] and rect[1] <= y <= rect[3]:
                hits.add(line)
                break
        else:
            # 带版权行的版式允许页眉页脚。版心散落的字可能是正文，整页保留。
            if not has_footer or 0.09 <= y <= 0.91:
                return []
    for row in rows:
        if any(len(lines[a] & lines[b]) < _MIN_CROSSINGS for a, b in zip(row, row[1:], strict=False)):
            return []
    return list(lines)


class _Field(NamedTuple):
    """同一原图坐标系内的文字片段。"""

    x: float
    y: float
    right: float
    height: float
    confidence: float
    text: str
    first_word_xywh: tuple[int, int, int, int]
    next_x: float


def _icon_prefix(item: _Field, image: Image.Image) -> str:
    """仅标注竖屏边缘的孤立符号、明显有间隔的实色方形图标，保留原始转录。"""
    word = item.text.partition(" ")[0]
    left, top, width, height = item.first_word_xywh
    if (not 0 < width <= _MAX_ICON_SIDE or not 0 < height <= _MAX_ICON_SIDE
            or left < 0 or top < 0 or left + width > image.width or top + height > image.height
            or len(word) > 2 or any(c.isdigit() for c in word)):
        return ""
    square = 0.7 <= width / height <= 1.45
    if item.text == word:
        edge = item.y / image.height
        thin_bar = height <= 2 and width >= 6 * height and edge > 0.95
        if ((square or thin_bar) and image.height > 1.35 * image.width and len(word) == 1
                and (edge < 0.05 or edge > 0.91)):
            return word
        return ""
    if not square or item.next_x - (left + width) < width * 0.3:
        return ""
    with image.crop((left, top, left + width, top + height)) as patch:
        histogram = patch.convert("HSV").getchannel("S").histogram()
    return word if sum(histogram[_ICON_SATURATION:]) >= width * height * _MIN_ICON_COVERAGE else ""


def _screen_fields(tsv: str, scale: float) -> list[_Field]:
    """稀疏模式下一个标签可能包含多个词，先按识别器行号还原。"""
    groups: dict[tuple[str, ...], list[list[str]]] = {}
    for line in tsv.splitlines():
        fields = line.split("\t", 11)
        if fields[0] == "5" and len(fields) == 12 and fields[-1].strip():
            groups.setdefault(tuple(fields[2:5]), []).append(fields)
    if len(groups) > _MAX_SCREEN_LINES:
        return []
    result = []
    for group in groups.values():
        x = min(int(f[6]) for f in group)
        y = min(int(f[7]) for f in group)
        right = max(int(f[6]) + int(f[8]) for f in group)
        bottom = max(int(f[7]) + int(f[9]) for f in group)
        confidence = sum(float(f[10]) for f in group) / len(group)
        text = " ".join(f[11].strip() for f in group)
        if not (0 <= x < right and 0 <= y < bottom and 0 <= confidence <= 100):
            return []
        if any(c.isalnum() for c in text):
            result.append(_Field(x / scale, (y + bottom) / (2 * scale), right / scale, (bottom - y) / scale,
                                 confidence, text, (round(int(group[0][6]) / scale), round(int(group[0][7]) / scale),
                                                    round(int(group[0][8]) / scale), round(int(group[0][9]) / scale)),
                                 int(group[1][6]) / scale if len(group) > 1 else 0))
    return result


def screen_scale(tsv: str) -> float:
    """低置信度常来自小字，用全部有字区域的中位高度估算补读倍率，避免大标题影响全图。"""
    heights = [f.height for f in _screen_fields(tsv, 1)]
    if not heights:
        return _MIN_SCREEN_SCALE
    return min(_MAX_SCREEN_SCALE, max(_MIN_SCREEN_SCALE, round(_SCREEN_TEXT_TARGET / median(heights), 1)))


def screen_rows(
    tsv: str, *, enlarged: str = "", scale: float = _MIN_SCREEN_SCALE,
    image: Image.Image | None = None, icons: list[tuple[str, str]] | None = None,
) -> list[str]:
    """两种尺度中只采纳同位的一个读数，保留另一尺度补出的独立字段。"""
    try:
        original = _screen_fields(tsv, 1)
        zoomed = _screen_fields(enlarged, scale) if enlarged else []
    except (ValueError, OverflowError):
        return []
    if not original or (enlarged and not zoomed):
        return []
    fields = original + zoomed
    if sum(f.confidence for f in fields) < _SCREEN_CONFIDENCE * len(fields):
        return []
    chosen: list[_Field] = []
    for fragment in sorted(fields, key=lambda f: -f.confidence):
        if fragment.confidence < _SCREEN_CONFIDENCE:
            break
        if any(abs(fragment.y - other.y) < (fragment.height + other.height) / 2
               and min(fragment.right, other.right) > max(fragment.x, other.x) for other in chosen):
            continue
        chosen.append(fragment)
    rows: list[list[_Field]] = []
    for fragment in sorted(chosen, key=lambda f: f.y):
        if not rows or fragment.y - rows[-1][0].y > min(fragment.height, rows[-1][0].height) * 0.5:
            rows.append([])
        rows[-1].append(fragment)
    # 单个孤立字符多为移动端状态栏、图标和导航符号，不用它们满足有效行数。
    lines = ["\t".join(f.text for f in sorted(row)) for row in rows]
    if sum(sum(c.isalnum() for c in line) > 1 for line in lines) < _MIN_SCREEN_ROWS:
        return []
    if image is not None and icons is not None:
        counts = Counter("".join(f.text.split()) for f in chosen)
        for row in rows:
            for item in sorted(row):
                if counts["".join(item.text.split())] == 1 and (prefix := _icon_prefix(item, image)):
                    icons.append((item.text, prefix))
    return lines
