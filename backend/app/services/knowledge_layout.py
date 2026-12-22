"""从 Poppler 和 Tesseract 提取可核验的页内位置。"""

import re
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable
from unicodedata import normalize

from defusedxml.ElementTree import fromstring  # type: ignore[import-untyped]

Word = tuple[str, float, float, float, float]
MAX_BOXES = 128


def _key(text: str) -> str:
    """忽略排版空白和目录引导点，保留原文用于最终展示。"""
    return re.sub(r"[\s.·…]", "", normalize("NFKC", text))


class PageLayout:
    """按阅读顺序记录词的文本偏移和相对坐标。"""

    def __init__(self, width: float, height: float, lines: Iterable[list[Word]]) -> None:
        """无效坐标不能用于预览定位。"""
        self.raw: list[Word] = []
        self.words: list[tuple[int, list[float]]] = []
        self.ends: list[int] = []
        self.lines: list[str] = []
        offset = 0
        for index, line in enumerate(lines):
            fragments = []
            for text, x, y, right, bottom in line:
                key = _key(text)
                if not key:
                    continue
                if not (0 <= x < right <= width and 0 <= y < bottom <= height):
                    raise ValueError("词框超出页面")
                fragments.append(key)
                offset += len(key)
                self.ends.append(offset)
                self.raw.append((text, x / width, y / height, right / width, bottom / height))
                self.words.append((index, [x / width, y / height, right / width, bottom / height]))
            if fragments:
                self.lines.append("".join(fragments))
        self.text = "".join(self.lines)

    def order(self, text: str) -> str:
        """仅在各行一一对应时采用版面顺序，保留原有空格及段落。"""
        lines = text.splitlines()
        mapping = {_key(line): line for line in lines}
        if len(mapping) == len(lines) and Counter(mapping.keys()) == Counter(self.lines):
            return "\n".join(mapping[key] for key in self.lines)
        return text

    def boxes(self, text: str) -> list[list[float]]:
        """只接受唯一连续命中，按行合并相邻词框。"""
        key = _key(text)
        start = self.text.find(key)
        if not key or start < 0 or self.text.find(key, start + 1) >= 0:
            return []
        rects: dict[int, list[float]] = {}
        for i in range(bisect_right(self.ends, start), bisect_right(self.ends, start + len(key) - 1) + 1):
            line, box = self.words[i]
            if len(rects) >= MAX_BOXES and line not in rects:
                return []
            a, b, c, d = rects.get(line, box)
            rects[line] = [min(a, box[0]), min(b, box[1]), max(c, box[2]), max(d, box[3])]
        return [[round(value, 6) for value in rect] for rect in rects.values()]

    @classmethod
    def from_tsv(cls, data: str) -> "PageLayout":
        """复用文字识别结果，避免再次 OCR。"""
        rows: dict[tuple[str, ...], list[Word]] = {}
        width = height = 0
        for line in data.splitlines():
            fields = line.split("\t", 11)
            if fields[0] == "1":
                width, height = map(int, fields[8:10])
            elif fields[0] == "5" and len(fields) == 12:
                x, y, w, h = map(int, fields[6:10])
                rows.setdefault(tuple(fields[2:5]), []).append((fields[11], x, y, x + w, y + h))
        return cls(width, height, rows.values())


def read_layout(data: bytes) -> list[PageLayout]:
    """读取裁剪后的页面，禁止解析外部实体。"""
    pages = []
    for page in fromstring(data).iter():
        if page.tag.rsplit("}", 1)[-1] != "page":
            continue
        lines = []
        for line in page.findall(".//{*}line"):
            lines.append([
                (word.text or "", float(word.attrib["xMin"]), float(word.attrib["yMin"]),
                 float(word.attrib["xMax"]), float(word.attrib["yMax"]))
                for word in line.findall("{*}word")
            ])
        pages.append(PageLayout(float(page.attrib["width"]), float(page.attrib["height"]), lines))
    return pages
