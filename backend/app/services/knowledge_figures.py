"""文控插图的阅读预览和结构化证据。"""

import base64
import re
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

from PIL import Image

from app.services.image_understanding import Transcription

_MAX_THUMB = 96 * 1024
_DOCUMENT_BUDGET = 6 * 1024 * 1024
_SIZES = (1024, 768, 512)
_MIN_SIDE = 48


@dataclass
class FigureStore:
    """按原件内的可见图生成预览，避免重复向下游传递大图。"""

    previews: dict[str, str] = field(default_factory=dict)
    remaining: int = _DOCUMENT_BUDGET

    def capture(self, key: str, path: Path) -> None:
        """仅使用已裁剪的 OCR 输入，不读取隐藏区域，预览失败不影响识别。"""
        if key in self.previews or self.remaining <= 0:
            return
        try:
            with Image.open(path) as image:
                self.capture_pixels(key, image)
        except (OSError, ValueError, Image.DecompressionBombError):
            return

    def capture_pixels(self, key: str, image: Image.Image) -> None:
        """分图和整图共用预览预算，传入可缩放的局部副本。"""
        if key in self.previews or self.remaining <= 0 or min(image.size) < _MIN_SIDE:
            return
        try:
            for size in _SIZES:
                image.thumbnail((size, size))
                with BytesIO() as data, image.convert("RGB") as rgb:
                    rgb.save(data, "JPEG", quality=80)
                    if data.tell() <= min(_MAX_THUMB, self.remaining):
                        self.previews[key] = base64.b64encode(data.getvalue()).decode("ascii")
                        self.remaining -= data.tell()
                        return
        except (OSError, ValueError, Image.DecompressionBombError):
            return

    def discard(self, key: str) -> None:
        """已能展示分图时释放整页预览占用。"""
        if encoded := self.previews.pop(key, None):
            self.remaining += len(base64.b64decode(encoded))


def approval_rows(text: str) -> list[str]:
    """只识别具有完整表头及逐行打回点标志的审批表，不能据此猜测分支。"""
    lines = [s.strip() for s in text.splitlines() if s.strip()]
    if not {"步骤类型", "步骤名称", "打回点"}.issubset({s.rstrip("*＊") for s in lines}):
        return []
    rows: list[str] = []
    start = next(i for i, s in enumerate(lines, 1) if s.rstrip("*＊") == "打回点")
    for index in range(start, len(lines)):
        if re.fullmatch(r"[□☐☑✓√]\s*(是|否)", lines[index]):
            if index - start < 2 or len(lines[start]) > 60 or not lines[index - 1].isdigit():
                return []
            rows.append(lines[start])
            start = index + 1
    return rows if 2 <= len(rows) <= 40 else []


def figure_notes(result: Transcription) -> tuple[str, dict[str, object]]:
    """结构和描述可检索，原文转录不受生成内容污染。"""
    if result.figure_type == "architecture":
        # 只有图中文字能支撑分层名称，布局方向和依赖关系没有箭线证据。
        names = list(dict.fromkeys(re.findall(
            r"(?m)^[ \t]*([\w\u4e00-\u9fff]{1,14}层)(?=[ \t]*[:：\n]|[ \t]*$)", result.text,
        )))
        notes = "架构分层：" + "、".join(names) if 2 <= len(names) <= 20 else ""
        return notes, {"figure_type": "architecture"}
    edges = result.relations()
    steps = result.ordered_steps()
    if result.figure_type == "other" and result.description:
        steps = approval_rows(result.text)
    info: dict[str, object] = {"figure_type": "steps" if steps else result.figure_type}
    parts = []
    if edges:
        parts.append("流程连线（模型解读）\n" + "\n".join(edges))
    if steps:
        parts.append("步骤表（按原表顺序）\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1)))
    if result.description.strip():
        parts.append(result.description.strip())
    return "\n\n".join(parts), info


def retrieval_positions(positions: list[object], *, evidence: bool = False) -> list[object]:
    """图片和检索文本仅限索引内部，图标原始识别值不应随引用传给问答模型。"""
    private = {"figure_jpeg", "index_text"}
    if evidence:
        private.update({
            "fulltext_version", "fulltext_prefix", "fulltext_continue", "fulltext_body",
            "search_hints", "overlap_text", "suggested_question", "screen_icons", "screen_fields", "heading_anchor",
            "table_previous_row",
        })
    return [{k: v for k, v in p.items() if k not in private} if isinstance(p, dict) else p for p in positions]


def flow_scope(position: object) -> tuple[str, int] | None:
    """用来源和分图号隔离证据，兼容没有独立父块的旧索引。"""
    if not isinstance(position, dict):
        return None
    part = position.get("figure_part")
    if not isinstance(part, int) or part < 1:
        return None
    source = position.get("figure_id") or (position.get("page"), position.get("image"), position.get("paragraph"))
    return str(source), part
