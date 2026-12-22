"""适配 RAGFlow v1.1.0 DeepDOC 模型，在原生解析进程内处理可见像素。

预处理和后处理参考 infiniflow/ragflow internal/deepdoc/native，见 third_party。
阅读顺序、原文校验、资源限额和表格保守回退为序列的实现。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from itertools import batched
from math import ceil
from time import monotonic
from typing import Any

import numpy as np
from numpy.typing import NDArray
from PIL import Image

from app.services.knowledge_general import assets
from app.services.knowledge_layout import PageLayout, Word
from app.services.knowledge_regions import RelativeBox, detect_grid_geometry

_LAYOUT = 1024
_TABLE = 640
_DETECT = 960
_STRIDE = 32
_LINE_HEIGHT = 48
# 密集文字页用 Tesseract，避免宽行在批量识别时把整批图片补齐到最大宽度。
_MAX_LINES = 12
_MAX_REGIONS = 100
_BATCH = 8
_MAX_TABLES = 6
_MAX_WIDTH = 2048
_MIN_CONFIDENCE = 0.5
_Float = NDArray[np.float32]


@dataclass(frozen=True)
class Region:
    """模型类别和相对坐标，表格内的相对坐标只用于行列归属。"""

    kind: int
    box: RelativeBox


@lru_cache(maxsize=4)
def _session(name: str) -> Any:
    """每个进程复用模型，防止每页加载和多线程争抢。"""
    import onnxruntime as ort  # type: ignore[import-untyped]

    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.enable_cpu_mem_arena = False
    return ort.InferenceSession(
        str(assets() / (name + ".ort")), sess_options=options, providers=["CPUExecutionProvider"]
    )


def _predict(name: str, pixels: NDArray[Any]) -> _Float:
    """统一为 NCHW，运行时错误隔离在可选的本地增强层。"""
    try:
        model = _session(name)
        data = np.ascontiguousarray(pixels.transpose(0, 3, 1, 2), dtype=np.float32)
        return np.asarray(model.run(None, {model.get_inputs()[0].name: data})[0], dtype=np.float32)
    except Exception as exc:
        # 不同平台的 ORT 原生异常没有共同的专用 Python 基类。
        raise RuntimeError(f"本地 DeepDOC 模型 {name} 无法推理") from exc


def detect(image: Image.Image, *, table: bool = False) -> list[Region]:
    """版面等比居中，表格拉伸。还原坐标后按类别抑制重叠候选。"""
    import cv2

    size = _TABLE if table else _LAYOUT
    scale = size / max(image.size)
    w, h = (size, size) if table else (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    x, y = (size - w) // 2, (size - h) // 2
    canvas = Image.new("RGB", (size, size), (114, 114, 114))
    canvas.paste(image.resize((w, h), Image.Resampling.BILINEAR), (x, y))
    pixels = np.asarray(canvas, dtype=np.float32)[None] / 255
    if table:
        out = _predict("tsr", pixels[..., ::-1])[0].T
        bounds = np.column_stack((out[:, :2] - out[:, 2:4] / 2, out[:, :2] + out[:, 2:4] / 2))
        scores, labels = out[:, 4:].max(axis=1), out[:, 4:].argmax(axis=1)
    else:
        out = _predict("layout", pixels)[0]
        bounds, scores, labels = out[:, :4], out[:, 4], out[:, 5].astype(int)
    boxes = np.clip((bounds - [x, y, x, y]) / [w, h, w, h], 0, 1)
    threshold = 0.2 if table else 0.08
    result: list[Region] = []
    for label in np.unique(labels):
        mask = (labels == label) & (scores > threshold) & (boxes[:, 2] > boxes[:, 0]) & (boxes[:, 3] > boxes[:, 1])
        if not mask.any():
            continue
        selected = boxes[mask]
        xywh = selected.copy()
        xywh[:, 2:] -= xywh[:, :2]
        for i in cv2.dnn.NMSBoxes(xywh.tolist(), scores[mask].tolist(), threshold, 0.2 if table else 0.45):
            a, b, c, d = selected[i].tolist()
            result.append(Region(int(label), (a, b, c, d)))
    return result if len(result) <= _MAX_REGIONS else []


def reading_order(regions: list[Region]) -> list[Region]:
    """按通栏区域切出阅读区段，再用实际水平投影识别多栏。"""
    ordered = sorted(regions, key=lambda r: (r.box[1], r.box[0]))
    result: list[Region] = []
    band: list[Region] = []

    def flush() -> None:
        """分栏时按从左到右的实际列区间输出，栏内从上到下。"""
        columns: list[list[Region]] = []
        right = 0.
        for region in sorted(band, key=lambda r: (r.box[0], r.box[1])):
            if not columns or region.box[0] >= right:
                columns.append([])
                right = region.box[2]
            columns[-1].append(region)
            right = max(right, region.box[2])
        # 仅水平分离不代表多栏，例如逐行缩进的列表。纵向不重叠时沿页内顺序。
        extents = [(min(r.box[1] for r in col), max(r.box[3] for r in col)) for col in columns]
        if len(extents) > 1 and any(a[1] <= b[0] or b[1] <= a[0]
                                    for a, b in zip(extents, extents[1:], strict=False)):
            result.extend(sorted(band, key=lambda r: (r.box[1], r.box[0])))
            band.clear()
            return
        for column in columns:
            result.extend(sorted(column, key=lambda r: (r.box[1], r.box[0])))
        band.clear()

    for item in ordered:
        if item.box[2] - item.box[0] >= 0.66:
            flush()
            result.append(item)
        else:
            band.append(item)
    flush()
    return result


def cells(grid: list[Region], words: Sequence[Word], *, allow_blank_header: bool = False) -> list[list[str]]:
    """按模型预测的跨行跨列区域归属文字，异常表格退回原文。"""
    rows = sorted((r.box for r in grid if r.kind == 2), key=lambda b: b[1])
    cols = sorted((r.box for r in grid if r.kind == 1), key=lambda b: b[0])
    if not (2 <= len(rows) <= 48 and 2 <= len(cols) <= 16):
        return []
    matrix = [[""] * len(cols) for _ in rows]
    spans: dict[tuple[int, int], tuple[int, int]] = {}
    for region in (r.box for r in grid if r.kind == 5):
        rr = [i for i, row in enumerate(rows) if region[1] <= (row[1] + row[3]) / 2 <= region[3]]
        cc = [i for i, col in enumerate(cols) if region[0] <= (col[0] + col[2]) / 2 <= region[2]]
        if not rr or not cc or len(rr) * len(cc) < 2:
            return []
        for i in rr:
            for j in cc:
                if (i, j) in spans:
                    return []
                spans[(i, j)] = (rr[0], cc[0])
    for text, x, y, end, bottom in words:
        rr = [i for i, row in enumerate(rows) if row[1] <= (y + bottom) / 2 <= row[3]]
        cc = [i for i, col in enumerate(cols) if col[0] <= (x + end) / 2 <= col[2]]
        targets = {spans.get((i, j), (i, j)) for i in rr for j in cc}
        if len(targets) != 1 or "|" in text:
            return []
        i, j = next(iter(targets))
        matrix[i][j] = (matrix[i][j] + " " + text).strip()
    return matrix if (allow_blank_header or all(matrix[0][j] or (0, j) in spans for j in range(len(cols)))) and all(
        any(row) or any((i, j) in spans for j in range(len(cols))) for i, row in enumerate(matrix)
    ) else []


@dataclass
class TableLayout:
    """表格矩阵、原件列中心、行框和实际表头行数。"""

    rows: list[list[str]]
    columns: list[float]
    row_boxes: list[list[float]]
    header_rows: int


def _ruled_table_layout(image: Image.Image, box: RelativeBox, words: list[Word],
                        headers: list[RelativeBox]) -> TableLayout | None:
    """实际闭合网格覆盖整个表格且每个词都能唯一归属时，优先使用真实线条。"""
    x, y, end, bottom = box
    h = bottom - y
    left, top, right, low = (max(0., x - 0.015), max(0., y - 0.015),
                             min(1., end + 0.015), min(1., bottom + 0.015))
    extra = image.crop((round(left * image.width), round(top * image.height),
                        round(right * image.width), round(low * image.height)))
    detected = detect_grid_geometry(extra)
    if not detected:
        return None
    _, xs, ys = detected
    columns = [left + v / extra.width * (right - left) for v in xs]
    boundaries = [top + v / extra.height * (low - top) for v in ys]
    if max(abs(columns[0] - x), abs(columns[-1] - end),
           abs(boundaries[0] - y), abs(boundaries[-1] - bottom)) > 0.035:
        return None
    grid = [Region(1, (a, boundaries[0], b, boundaries[-1]))
            for a, b in zip(columns, columns[1:], strict=False)]
    row_boxes = [(columns[0], a, columns[-1], b) for a, b in zip(boundaries, boundaries[1:], strict=False)]
    grid.extend(Region(2, row) for row in row_boxes)
    rows = cells(grid, words, allow_blank_header=True)
    if not rows:
        return None
    count = 0
    for row in row_boxes:
        if not any(a <= 0.2 and c >= 0.8 and y + b * h <= (row[1] + row[3]) / 2 <= y + d * h
                   for a, b, c, d in headers):
            break
        count += 1
    if count >= len(rows):
        return None
    return TableLayout(rows, [round((a + b) / 2, 6) for a, b in zip(columns, columns[1:], strict=False)],
                       [list(row) for row in row_boxes], count)


def table_layout(image: Image.Image, box: RelativeBox, words: list[Word]) -> TableLayout | None:
    """将页内文字映射到表格裁剪区，行列检测不生成新文本。"""
    x, y, end, bottom = box
    w, h = end - x, bottom - y
    if w * image.width < 48 or h * image.height < 48:
        return None
    crop = image.crop((x * image.width, y * image.height, end * image.width, bottom * image.height))
    relative = [(t, (a - x) / w, (b - y) / h, (c - x) / w, (d - y) / h) for t, a, b, c, d in words]
    grid = detect(crop, table=True)
    row_bounds = sorted((r.box for r in grid if r.kind == 2), key=lambda b: b[1])
    col_bounds = sorted((r.box for r in grid if r.kind == 1), key=lambda b: b[0])
    headers = [r.box for r in grid if r.kind == 3]
    if ruled := _ruled_table_layout(image, box, words, headers):
        return ruled
    count = 0
    for row in row_bounds:
        if not any(a <= 0.2 and c >= 0.8 and b <= (row[1] + row[3]) / 2 <= d for a, b, c, d in headers):
            break
        count += 1
    rows = cells(grid, relative, allow_blank_header=count == 0)
    if not rows or count >= len(rows):
        return None
    return TableLayout(rows, [round(x + (a + c) / 2 * w, 6) for a, _, c, _ in col_bounds],
                       [[round(x + a * w, 6), round(y + b * h, 6),
                         round(x + c * w, 6), round(y + d * h, 6)] for a, b, c, d in row_bounds], count)


def table_rows(image: Image.Image, box: RelativeBox, words: list[Word]) -> list[list[str]]:
    """保留已有调用接口。"""
    layout = table_layout(image, box, words)
    return layout.rows if layout else []


def _lines(image: Image.Image) -> list[tuple[int, int, int, int]]:
    """按概率图提取水平文本行，过密页面保留给原 OCR。"""
    import cv2

    scale = min(1.0, _DETECT / max(image.size))
    w, h = [max(1, round(n * scale / _STRIDE)) * _STRIDE for n in image.size]
    pixels = np.asarray(image.resize((w, h), Image.Resampling.BILINEAR), dtype=np.float32) / 255
    normalized = (pixels - np.array([0.485, 0.456, 0.406], np.float32)) / np.array([0.229, 0.224, 0.225], np.float32)
    mask = _predict("det", normalized[None])[0, 0]
    contours, _ = cv2.findContours((mask > 0.3).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    boxes = []
    for contour in contours:
        x, y, width, height = cv2.boundingRect(contour)
        if min(width, height) < 2 or mask[y : y + height, x : x + width].mean() < _MIN_CONFIDENCE:
            continue
        pad = min(width, height) * 0.55
        a, b = max(0, x - pad), max(0, y - pad)
        c, d = min(w, x + width + pad), min(h, y + height + pad)
        box = (
            round(a * image.width / w),
            round(b * image.height / h),
            round(c * image.width / w),
            round(d * image.height / h),
        )
        if box[2] > box[0] and box[3] > box[1]:
            boxes.append(box)
    return sorted(boxes, key=lambda box: (box[1], box[0])) if len(boxes) <= _MAX_LINES else []


@lru_cache(maxsize=1)
def _alphabet() -> list[str]:
    """保留 CTC 空白索引和末尾空格。"""
    return ["", *(assets() / "ocr.res").read_text(encoding="utf8").splitlines(), " "]


def recognize(image: Image.Image, deadline: float) -> tuple[str, PageLayout] | None:
    """按行批量解码，超时、缺行或低置信度时整页回退，不以残缺结果替换原识别。"""
    alphabet = _alphabet()
    lines: list[list[Word]] = []
    boxes = _lines(image)
    if any((right - x) / (bottom - y) > 18 for x, y, right, bottom in boxes):
        return None
    for batch in batched(boxes, _BATCH, strict=False):
        if monotonic() >= deadline:
            return None
        widths = [min(_MAX_WIDTH, ceil(_LINE_HEIGHT * (c - a) / (d - b))) for a, b, c, d in batch]
        pixels = np.zeros((len(batch), _LINE_HEIGHT, max(320, *widths), 3), np.float32)
        for i, (rect, width) in enumerate(zip(batch, widths, strict=True)):
            crop = image.crop(rect).resize((width, _LINE_HEIGHT), Image.Resampling.BILINEAR)
            pixels[i, :, :width] = np.asarray(crop, dtype=np.float32)[:, :, ::-1] / 127.5 - 1
        for rect, logits in zip(batch, _predict("rec", pixels), strict=True):
            labels = logits.argmax(axis=1)
            keep = (labels != 0) & (labels != np.roll(labels, 1))
            keep[0] = labels[0] != 0
            if not keep.any() or logits.max(axis=1)[keep].mean() < _MIN_CONFIDENCE:
                continue
            text = "".join(alphabet[k] for k in labels[keep]).strip()
            if text:
                lines.append([(text, *rect)])
    if not lines or len(lines) < 0.75 * len(boxes):
        return None
    return "\n".join(line[0][0] for line in lines), PageLayout(*image.size, lines)


@dataclass
class Block:
    """同一区域只引用一次源文字。"""

    region: Region
    text: str
    table: list[list[str]]
    table_layout: TableLayout | None = None


def arrange(image: Image.Image, regions: list[Region], layout: PageLayout, source: str) -> list[Block]:
    """仅在源文字一致时重排。未命中的字留在原行，覆盖不全时回退。"""
    from collections import Counter
    from unicodedata import normalize

    if not regions or not layout.raw or len(layout.raw) > 5000:
        return []
    if Counter("".join(normalize("NFKC", source).split())) != Counter(
        "".join(normalize("NFKC", "".join(w[0] for w in layout.raw)).split())
    ):
        return []
    by_region: dict[Region, dict[int, list[Word]]] = {}
    outside: dict[int, list[Word]] = {}
    # 先匹配表格，避免检测到的表内文字被正文区域抢走。
    candidates = sorted(regions, key=lambda r: (r.kind != 5, r.kind == 3))
    for word, (line, _) in zip(layout.raw, layout.words, strict=True):
        _, x, y, end, bottom = word
        for r in candidates:
            a, b, c, d = r.box
            if a <= (x + end) / 2 <= c and b <= (y + bottom) / 2 <= d:
                by_region.setdefault(r, {}).setdefault(line, []).append(word)
                break
        else:
            outside.setdefault(line, []).append(word)
    if not by_region or len(outside) > _MAX_REGIONS:
        return []
    for line, words in outside.items():
        rect = (min(w[1] for w in words), min(w[2] for w in words), max(w[3] for w in words), max(w[4] for w in words))
        by_region.setdefault(Region(1, rect), {})[line] = words
    blocks = []
    tables = 0
    for region in reading_order(list(by_region)):
        # PDF 的内部对象顺序可能与视觉顺序不同；同一识别区域内依据真实词框整理行。
        lines = sorted(by_region[region].values(), key=lambda line: min(word[2] for word in line))
        lines = [sorted(line, key=lambda word: word[1]) for line in lines]
        table = None
        if region.kind == 5 and tables < _MAX_TABLES:
            tables += 1
            table = table_layout(image, region.box, [w for line_words in lines for w in line_words])
        text = "\n".join(" ".join(w[0] for w in line_words) for line_words in lines)
        blocks.append(Block(region, text, table.rows if table else [], table))
    return blocks
