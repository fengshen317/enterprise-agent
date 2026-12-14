"""在离线 worker 中验收固定的两份文控样本，原文只写入指定目录。"""

import json
import sys
from dataclasses import asdict
from pathlib import Path
from time import perf_counter

from app.services.knowledge_parsing import parse_knowledge_document


def check(source: Path, output: Path) -> None:
    """检查原文定位与补识别，避免仅用分块数量判定解析成功。"""
    start = perf_counter()
    chunks = parse_knowledge_document(
        source.name, source.read_bytes(), structured=True, tesseract_command="tesseract", pdftoppm_command="pdftoppm",
    )
    rows = [(c.positions[0], c.text) for c in chunks if c.positions and isinstance(c.positions[0], dict)]
    if len(rows) != len(chunks) or any(not pos.get("parent_id") for pos, _ in rows):
        raise ValueError("分块缺少位置或父级")
    native = [(pos, text) for pos, text in rows if not pos.get("ocr")]
    images = [pos for pos, _ in rows if pos.get("ocr")]
    if source.suffix.lower() == ".pdf":
        anchors = {1: "文控管理项目", 3: "项目建设背景", 12: "借阅事由", 22: "证书到期", 27: "检索便捷"}
        if {pos["page"] for pos, _ in native} != set(range(1, 28)) or not any(p["page"] == 8 for p in images):
            raise ValueError("PDF 页覆盖不足或第 8 页无图片文字")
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
