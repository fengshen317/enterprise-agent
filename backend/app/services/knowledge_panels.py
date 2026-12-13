"""长扫描页的横版幻灯片分区与稀疏文本恢复。"""

import re
from collections.abc import Callable
from typing import NamedTuple

from PIL import Image


class Line(NamedTuple):
    """保留行坐标，便于区分纵向编号卡片和正文列表。"""

    x: int
    y: int
    width: int
    height: int
    text: str


def panel_count(image: Image.Image) -> int:
    """要求每个预期拼接点都有横向明暗突变，避免误切普通文本。"""
    count = round(image.height * 16 / (image.width * 9))
    if not 2 <= count <= 6 or abs(image.height / count / image.width - 9 / 16) > 0.008:
        return 1
    stripe = image.convert("L").resize((1, image.height)).tobytes()
    for index in range(1, count):
        y = round(index * image.height / count)
        if y < 5 or y + 5 >= image.height or abs(stripe[y - 5] - stripe[y + 5]) < 32:
            return 1
    return count


def _lines(tsv: str) -> list[Line]:
    """按 Tesseract 的行分组，避免依赖 OCR 输出的空格对齐。"""
    lines: list[Line] = []
    box: tuple[int, int, int, int] | None = None
    for row in tsv.splitlines():
        cells = row.split("\t", 11)
        if len(cells) != 12:
            continue
        if cells[0] == "4":
            box = (int(cells[6]), int(cells[7]), int(cells[8]), int(cells[9]))
            lines.append(Line(*box, ""))
        elif cells[0] == "5" and box:
            lines[-1] = Line(*box, (lines[-1].text + " " + cells[-1]).strip())
    return [line for line in lines if line.text]


def read_panel(image: Image.Image, recognize: Callable[[Image.Image, str], str]) -> list[str]:
    """识别编号卡片、对齐列表及反白封面，普通版面沿用整块识别。"""
    lines = _lines(recognize(image, "tsv"))
    numbers = [line for line in lines if re.fullmatch(r"[O0-9]\d", line.text)]
    cards: list[tuple[int, str]] = []
    for num in numbers:
        center = num.x + num.width / 2
        matches = [line for line in lines if line.x <= center <= line.x + line.width
                   and num.height <= line.y - num.y <= num.height * 3 and len(line.text) >= 2]
        if matches:
            value = int(num.text.replace("O", "0"))
            cards.append((value, f"{value:02} {matches[0].text}"))
    if len(cards) >= 3 and len({key for key, _ in cards}) == len(cards):
        return [text for _, text in sorted(cards)]

    # 同一列连续的长行用单个文本区再次识别，跳过与正文分离的项目符号。
    body = [line for line in lines if line.width > image.width * 0.3 and line.height < image.height * 0.08
            and len(line.text) >= 6]
    if len(body) >= 3 and max(item.x for item in body) - min(item.x for item in body) < image.width * 0.05:
        top = min(item.y for item in body)
        bottom = max(item.y + item.height for item in body)
        left = min(item.x for item in body)
        right = max(item.x + item.width for item in body)
        # 只在所有行都有空白分隔带时去除图标。
        mask = image.crop((left, top, right, bottom)).convert("L").point(lambda v: 255 if v < 155 else 0)
        columns = mask.getprojection()[0]
        gap = re.search("0{7,}", "".join(map(str, columns[:body[0].height * 2])).lstrip("0"))
        if gap and 0 < gap.start() < body[0].height:
            left += gap.end() - 2
        crop = image.crop((max(0, left - 4), max(0, top - 10), min(image.width, right + 10), bottom + 10))
        rows = recognize(crop, "6").strip().splitlines()
        titles = [line.text for line in lines if line.y < top and line.height >= image.height * 0.04
                  and len(line.text) > 1]
        if len(rows) >= len(body):
            return [*titles, *rows]

    if image.convert("L").resize((1, 1)).tobytes()[0] < 190:
        headings = [line for line in lines if line.width > image.width / 2 and line.height > image.height * 0.06]
        if headings:
            start = headings[0].y + headings[0].height
            inverse = image.crop((0, start, image.width, image.height)).convert("L").point(
                lambda v: 0 if v > 226 else 255,
            )
            return [headings[0].text, *recognize(inverse, "11").strip().splitlines()]
    return recognize(image, "6").strip().splitlines()
