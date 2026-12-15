"""从单栏履历的物理行恢复栏目、任职和项目边界。"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from pypdf import PageObject

_HEADING = re.compile(
    r"工作经历|工作经验|实习经历|专业技能|技能清单|个人项目|企业项目|项目经历|项目经验|教育经历|教育背景|"
    r"自我评价|个人简介|获奖经历|荣誉奖项|Projects|Experience|Education|Skills|Work Experience",
    re.IGNORECASE,
)
_DATE = r"(?:19|20)\d{2}(?:[./年-]\d{1,2}月?)?"
_PERIOD = re.compile(rf"\s{_DATE}\s*(?:[-–—~至]|to)\s*(?:{_DATE}|至今|现在|present)$", re.IGNORECASE)
_MAX_PAGE_CHARS = 24000
_MAX_TITLE = 128
_LEFT_COLUMN = 0.35
_MIN_GAP = 2
_SPACED_CJK = re.compile(r"(?<=[\u3400-\u9fff，。])[ \t]+(?=[\u3400-\u9fff，。])")


@dataclass
class ResumeSection:
    """完整标题随子块重复，条目仅在本项目内合并。"""

    title: str
    items: list[str] = field(default_factory=list)


def _ordered_lines(page: PageObject, text: str) -> list[str]:
    """只重排能和文字层逐行匹配且没有并排栏目的区域。"""
    anchors: dict[str, tuple[float, float]] = {}
    current = ""
    x = y = 0.0
    valid = True

    def visit(value: str, cm: Sequence[float], tm: Sequence[float], font: object, size: float) -> None:
        """按原始提取换行聚合同一行的多个字体片段。"""
        nonlocal current, x, y, valid
        for part in value.splitlines(keepends=True):
            if not current.strip() and part.strip():
                x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
                y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
            current += part
            if part.endswith(("\n", "\r")):
                key = current.strip()
                if key in anchors:
                    valid = False
                if key:
                    anchors[key] = x, y
                current = ""

    page.extract_text(visitor_text=visit)
    visit("\n", (), (), None, 0)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not valid or not all(line in anchors for line in lines):
        return []
    start = next(i for i, line in enumerate(lines) if _HEADING.fullmatch(line))
    # 顶部名片可横排，保留其原顺序；只重排第一个栏目以下的单栏正文。
    body = sorted(lines[start:], key=lambda line: -anchors[line][1])
    crop = page.cropbox
    last = float(crop.top) + _MIN_GAP
    for line in body:
        left, top = anchors[line]
        if not 0 <= left - float(crop.left) <= float(crop.width) * _LEFT_COLUMN:
            return []
        if not float(crop.bottom) <= top <= last - _MIN_GAP:
            return []
        last = top
    return lines[:start] + body


def resume_sections(page: PageObject, text: str) -> list[ResumeSection]:
    """要求多处独立栏目和任职时间共同出现，普通报告沿用通用解析。"""
    if page.rotation or len(text) > _MAX_PAGE_CHARS:
        return []
    lines = [line.strip() for line in text.splitlines()]
    if len({line for line in lines if _HEADING.fullmatch(line)}) < 2 or not any(_PERIOD.search(s) for s in lines):
        return []
    groups: list[ResumeSection] = []
    heading = ""
    for line in _ordered_lines(page, text):
        if _HEADING.fullmatch(line):
            heading = line
            groups.append(ResumeSection(heading))
            continue
        if heading and len(line) <= _MAX_TITLE - len(heading) - 3 and _PERIOD.search(line):
            title = heading + " / " + line
            if groups[-1].title == heading and not groups[-1].items:
                groups[-1].title = title
            else:
                groups.append(ResumeSection(title))
            continue
        if not groups:
            groups.append(ResumeSection(""))
        items = groups[-1].items
        if len(_SPACED_CJK.findall(line)) >= 4:
            line = re.sub(r" +", " ", _SPACED_CJK.sub("", line)).replace(" 　 ", "　")
        if (not heading or not items or items[-1].endswith(("。", "！", "？", ".", "；"))
                or items[-1].count(" · ") >= 2 or "　" in line[:20] or line.startswith(("•", "●", "- "))):
            items.append(line)
        else:
            # 数字、英文和中文交界保留可读空格，避免把排版折行当作段落。
            space = " " if items[-1][-1].isascii() or line[0].isascii() else ""
            items[-1] += space + line
    return groups
