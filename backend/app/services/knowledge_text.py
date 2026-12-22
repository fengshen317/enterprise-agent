"""可追溯的原生分块文本。原始正文永不覆盖，检索线索不冒充原文。"""

import re
from collections.abc import Sequence

from app.schemas.tools import CITATION_PREVIEW_CHARACTERS

_CONTEXT_LIMIT = 160
_DEFAULT_INDEX_LIMIT = 512
_NO_TEXT = "图片文字不清，请核对原图"
_LAYOUT_GAP = re.compile(r"[ ]{4,}")
_GARBLED = re.compile(r"[\s�_=~^·•.\-—|>#*\\]+")
_FRAGMENTS = re.compile(r"(?:[a-zA-Z]{1,3}\s+){2,}[a-zA-Z]{1,3}")
_ICON_MAX = 2


def _icons(pairs: object) -> dict[str, str]:
    """只采纳版面分析明确标注的完整字段，不按前缀对全段替换。"""
    icons: dict[str, str] = {}
    if isinstance(pairs, list):
        for pair in pairs:
            if isinstance(pair, (tuple, list)) and len(pair) == 2:
                field, prefix = pair
                if (isinstance(field, str) and isinstance(prefix, str)
                        and 0 < len(prefix) <= _ICON_MAX and field.startswith(prefix)):
                    icons[field] = prefix
    return icons


def _noise(line: str) -> bool:
    """只过滤孤立乱码行。不以短行、英文占比或字符重复为单独依据。"""
    if _GARBLED.fullmatch(line):
        return True
    if _FRAGMENTS.fullmatch(line):
        # 完整大写业务缩写和英文短句都保留。混合孤立字母常来自截图边框。
        tokens = line.split()
        return any(t.isupper() for t in tokens) and any(t.islower() or t.istitle() for t in tokens)
    return False


def reading_text(raw: str, positions: Sequence[object]) -> str:
    """仅处理有定位证据的图标和标为噪声的本地 OCR，保留表格及技术标识。"""
    pos = positions[0] if len(positions) == 1 else None
    if (isinstance(pos, dict) and pos.get("figure_type") == "flowchart" and pos.get("figure_part")
            and pos.get("ocr_source") == "vision" and "\n标注：" in raw):
        # 分区识别协议用顿号分隔独立标注。不能把连线上的动作词拼到节点说明的句尾。
        head, _, labels = raw.partition("\n标注：")
        actions, separator, note = labels.partition("\n说明：")
        if "、" in actions and "\n" not in actions:
            return (head + "\n" + "\n".join("标注：" + field for field in actions.split("、") if field)
                    + (separator + note if separator else ""))
    if isinstance(pos, dict) and pos.get("layout_type") == "image_panel" and pos.get("ocr_source") == "vision":
        return _screen_reading(raw, pos)
    if (not isinstance(pos, dict) or not pos.get("ocr") or pos.get("generated")
            or pos.get("ocr_source") == "vision" or pos.get("figure_part") or pos.get("figure_type") == "architecture"
            or pos.get("layout_type") == "image_table" or pos.get("table")):
        return raw
    icons = _icons(pos.get("screen_icons")) if pos.get("layout_type") == "image_panel" else {}
    noisy = pos.get("ocr_warning") == "noise"
    if not icons and not noisy:
        return raw
    lines = []
    for row in raw.splitlines():
        if icons:
            fields = [field.removeprefix(icons.get(field, "")).strip() for field in row.split("\t")]
            row = "\t".join(filter(None, fields))
        if noisy and _noise(row.strip()):
            continue
        if row.strip():
            lines.append(_LAYOUT_GAP.sub("\t", row.strip()) if noisy else row)
    return "\n".join(lines) or _NO_TEXT


def reading_override(raw: str, positions: Sequence[object]) -> str | None:
    """仅当有差异时增加阅读副本，避免传输重复正文。"""
    text = reading_text(raw, positions)
    return text if text != raw else None


def index_text(raw: str, positions: Sequence[object], *, limit: int = _DEFAULT_INDEX_LIMIT) -> str:
    """仅在图像证据前补充相邻的章节和图注，避免检索线索影响原文和引用。"""
    text = reading_text(raw, positions)
    pos = positions[0] if positions else None
    if not isinstance(pos, dict) or not (pos.get("image") or pos.get("ocr") or pos.get("generated")
                                         or pos.get("search_hints")):
        return text
    context: list[str] = []
    remaining = limit - len(text)
    for hint in pos.get("search_hints", []):
        if isinstance(hint, str) and len(hint) + 1 <= remaining and hint not in text and hint not in context:
            context.append(hint)
            remaining -= len(hint) + 1
    for key in ("section", "image_context"):
        value = pos.get(key)
        if isinstance(value, str) and (label := " ".join(value.split())[:_CONTEXT_LIMIT]):
            # 外部向量服务可能拒绝整批超限输入，补充线索只能使用当前分块的剩余预算。
            if len(label) + 1 <= remaining and label not in text and label not in context:
                context.append(label)
                remaining -= len(label) + 1
    return "\n".join([*context, text])


def index_positions(positions: Sequence[object], raw: str, derived: str) -> list[object]:
    """仅存有变化的检索副本，向量与文本查询使用相同输入，旧批次按原正文读取。"""
    if not positions or not isinstance(positions[0], dict):
        return list(positions)
    first = dict(positions[0])
    first.pop("index_text", None)
    if raw != derived:
        first["index_text"] = derived
    return [first, *positions[1:]]


_MAX_QUESTION_PAIRS = 24
_CJK_PAIR = re.compile(r"(?=([\u3400-\u9fff]{2}))")
_MAX_SCREEN_FIELDS = 48


def chinese_anchors(text: str, limit: int = _MAX_QUESTION_PAIRS) -> list[str]:
    """提取有顺序的汉字二元组，长问句均匀采样，避免产生无界谓词。"""
    pairs = list(dict.fromkeys(_CJK_PAIR.findall(text)))
    if len(pairs) <= limit:
        return pairs
    return [pairs[round(i * (len(pairs) - 1) / (limit - 1))] for i in range(limit)]


def screen_evidence(local: str, visual: str) -> dict[str, object]:
    """视觉转录常略过移动端顶栏，只有后续标题相同时才保留独立的本地标题。"""
    evidence: dict[str, object] = {}
    source = [line.strip() for line in local.splitlines() if line.strip()]
    rows = [line.strip() for line in visual.splitlines() if line.strip()]
    if not source or not rows:
        return evidence
    if (len(source) > 1 and re.fullmatch(r"[\u3400-\u9fff]{3,20}", source[0])
            and len(source[1]) >= 4 and source[1] == rows[0] and source[0] not in visual):
        evidence.update(local_heading=source[0], heading_anchor=source[1])
    # 仅当字段逐字匹配时恢复原来同排的分栏，不能把不同标签的值拼到一起。
    fields = [s for s in source if "\t" in s and s.replace("\t", " ") in rows]
    if fields:
        evidence["screen_fields"] = fields[:_MAX_SCREEN_FIELDS]
    return evidence


def _screen_reading(raw: str, pos: dict[str, object]) -> str:
    """只插入与当前分块首行匹配的标题，其余分块保留各自的原始定位。"""
    lines = raw.splitlines()
    pairs = pos.get("screen_fields")
    if isinstance(pairs, list):
        mapping = {s.replace("\t", " "): s for s in pairs if isinstance(s, str)}
        lines = [mapping.get(line, line) for line in lines]
    heading = pos.get("local_heading")
    if lines and isinstance(heading, str) and pos.get("heading_anchor") == lines[0]:
        lines.insert(0, heading)
    return "\n".join(lines)


def citation_excerpt(content: str, positions: Sequence[object]) -> str:
    """保留原始语序，以匹配子块为中心截取连续原文，旧来源继续截取开头。"""
    limit = CITATION_PREVIEW_CHARACTERS
    pos = positions[0] if positions else None
    span = pos.get("matched_span") if isinstance(pos, dict) else None
    if (len(content) <= limit or not isinstance(span, list) or len(span) != 2
            or not all(type(v) is int for v in span) or not 0 <= span[0] < span[1] <= len(content)):
        return content[:limit]
    before = max(0, (limit - (span[1] - span[0])) // 2)
    start = min(len(content) - limit, max(0, span[0] - before))
    return content[start:start + limit]


_NOISY_FACTOR = 0.6
_DESCRIPTION_FACTOR = 0.85
_NAMED_LAYOUT_FACTOR = 1.5
_TABLE_REQUEST = re.compile(r"(?:表格|[表清]单|表(?:里|中|内|上|，|的)|勾选|复选框)")
_LIST_REQUEST = re.compile(r"(?:哪|有)(?:几|[一二两三四五六七八九十\d]+)(?:种|个|条|项|类|步|点)")
_LIST_LINE = re.compile(r"(?m)^[ \t]*(?:[•●▪◆]|[-*][ \t]+|[（(]?\d+(?:[)）、]|\.(?!\d)))[ \t]*\S")


def evidence_weight(question: str, positions: Sequence[object], content: str = "") -> float:
    """只调整已有候选的顺序，指明图表时优先转录，无法确认依据时保留原排名。"""
    pos = positions[0] if positions else None
    if not isinstance(pos, dict):
        return 1.0
    if pos.get("ocr_warning") == "noise":
        return _NOISY_FACTOR
    if pos.get("generated"):
        return _DESCRIPTION_FACTOR
    if _LIST_REQUEST.search(question) and len(_LIST_LINE.findall(content)) >= 2:
        return _NAMED_LAYOUT_FACTOR
    if pos.get("figure_type") == "architecture" and "架构图" in question:
        return _NAMED_LAYOUT_FACTOR
    if (pos.get("layout_type") == "image_table" or pos.get("table")) and _TABLE_REQUEST.search(question):
        return _NAMED_LAYOUT_FACTOR
    return 1.0
