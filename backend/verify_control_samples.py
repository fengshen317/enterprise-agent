"""在离线 worker 中验收固定的两份文控样本，原文只写入指定目录。"""

import json
import re
import sys
from dataclasses import asdict
from pathlib import Path
from time import perf_counter

from app.services.knowledge_parsing import parse_knowledge_document

_PDF_PAGES = set(range(1, 28))
_IMAGE_PAGES = {8, 13, 19}
_FOOTER = re.compile(r"©[^\n]{0,68}版权所有\s*\d{1,4}")


def check_pdf_pages(rows: list[tuple[dict[str, object], str]]) -> None:
    """分开核验可选文字与图片页，纯版权页脚不能代替正文。

    Args:
        rows: 该 PDF 各块的首个位置和正文。

    Raises:
        ValueError: 页面超出样本范围，或没有来自预期来源的正文。
    """
    native: set[int] = set()
    images: set[int] = set()
    for position, text in rows:
        page = position.get("page")
        if not isinstance(page, int) or page not in _PDF_PAGES:
            raise ValueError(f"PDF 页码超出样本范围：{page}")
        if position.get("generated") or not any(
            line.strip() and not _FOOTER.fullmatch(line.strip()) for line in text.splitlines()
        ):
            continue
        (images if position.get("ocr") else native).add(page)
    if missing := _PDF_PAGES - _IMAGE_PAGES - native:
        raise ValueError(f"PDF 正文缺页：{sorted(missing)}")
    if missing := _IMAGE_PAGES - images:
        raise ValueError(f"PDF 缺少图片文字：{sorted(missing)}")


def check_pdf_screens(rows: list[tuple[dict[str, object], str]]) -> None:
    """核对样本的四张手机截图各自关联的文本、父块与页内位置。

    Args:
        rows: 本地结构化解析结果。

    Raises:
        ValueError: 读取顺序、截图或验证字段不符。
    """
    screens = [(pos, text) for pos, text in rows if pos.get("page") == 19 and pos.get("ocr")]
    terms = [("所属部门\t产品质量部",), ("全部分类", "深圳蓝凌", "广州蓝凌"),
             ("我的文件", "待我审的"), ("版本号\tV1.0",)]
    parents = {pos.get("parent_id") for pos, _ in screens}
    if len(screens) != len(terms) or None in parents or len(parents) != len(terms):
        raise ValueError("第 19 页截图没有分开或共用了父块")
    for i, ((pos, text), anchors) in enumerate(zip(screens, terms, strict=True)):
        boxes = pos.get("boxes")
        if (pos.get("layout_type") != "image_panel" or pos.get("panel") != i + 1 or not pos.get("figure_jpeg")
                or pos.get("screen_count") != len(terms) or pos.get("coordinate_system") != "page_ratio"
                or not isinstance(boxes, list) or len(boxes) != 1
                or not isinstance(boxes[0], list) or len(boxes[0]) != 4
                or not all(term in text for term in anchors)):
            raise ValueError(f"第 19 页第 {i + 1} 张截图的字段或原图缺失")
        left, top, right, bottom = boxes[0]
        if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1
                and (left + right > 1) == bool(i % 2) and (top + bottom > 1) == (i >= 2)):
            raise ValueError(f"第 19 页第 {i + 1} 张截图的位置不符")


def check(source: Path, output: Path) -> None:
    """检查原文定位与补识别，避免仅用分块数量判定解析成功。"""
    start = perf_counter()
    chunks = parse_knowledge_document(
        source.name, source.read_bytes(), structured=True, tesseract_command="tesseract", pdftoppm_command="pdftoppm",
    )
    rows = [(c.positions[0], c.text) for c in chunks if c.positions and isinstance(c.positions[0], dict)]
    if len(rows) != len(chunks) or any(not pos.get("parent_id") for pos, _ in rows):
        raise ValueError("分块缺少位置或父级")
    native = [(pos, text) for pos, text in rows if not pos.get("ocr") and not pos.get("generated")]
    images = [pos for pos, _ in rows if pos.get("ocr")]
    if source.suffix.lower() == ".pdf":
        anchors = {1: "文控管理项目", 3: "项目建设背景", 12: "借阅事由", 22: "证书到期", 27: "检索便捷"}
        check_pdf_pages(rows)
        check_pdf_screens(rows)
        for page, term in anchors.items():
            if not any(pos["page"] == page and term in text for pos, text in native):
                raise ValueError(f"第 {page} 页正文检查失败")
    else:
        paths = {str(pos.get("section", "")) for pos, _ in native}
        if not images or any("\t" in path for path in paths):
            raise ValueError("插图缺失或目录页码进入标题路径")
        for term in ("系统技术构成说明", "审批栏目", "数据容灾", "接口内容"):
            if not any(term in path for path in paths):
                raise ValueError(f"章节检查失败 {term}")
        for table, count in [(1, 8), (2, 11)]:
            included = {i for pos, _ in native if pos.get("table") == table
                        for i in range(pos["row_start"], pos["row_end"] + 1)}
            if included != set(range(1, count + 1)):
                raise ValueError(f"表格 {table} 行覆盖不足")
    with output.open("x", encoding="utf-8") as stream:
        json.dump([asdict(chunk) for chunk in chunks], stream, ensure_ascii=False)
    print(source.suffix, len(native), len(images), round(perf_counter() - start, 2), flush=True)


if __name__ == "__main__":
    pdf, word, destination = map(Path, sys.argv[1:])
    destination.mkdir(parents=True, exist_ok=True)
    check(pdf, destination / "pdf.json")
    check(word, destination / "docx.json")
