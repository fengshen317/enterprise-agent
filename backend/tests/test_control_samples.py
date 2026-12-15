"""确保验收不会把版权页脚、空白或生成说明计入扫描页正文。"""

import pytest

from verify_control_samples import check_pdf_pages


def test_sample_needs_both_native_text_and_real_ocr() -> None:
    """正文页和图片页走各自的验证分支，两边都不可用占位文本补齐。"""
    rows: list[tuple[dict[str, object], str]] = [
        ({"page": i}, "可读正文") for i in range(1, 28) if i not in {8, 13, 19}
    ]
    rows.extend(({"page": i, "ocr": True}, "图片中的文字") for i in (8, 13, 19))
    check_pdf_pages(rows)
    invalid: list[tuple[dict[str, object], str]] = [
        ({"page": 19, "ocr": True}, "©Landray 蓝凌 版权所有 18"),
        ({"page": 19, "generated": True}, "图片中可能有流程图"),
        ({"page": 19, "ocr": True}, " "),
        ({"page": 19}, "普通页脚"),
    ]
    for replacement in invalid:
        with pytest.raises(ValueError, match="19"):
            check_pdf_pages([*rows[:-1], replacement])
    with pytest.raises(ValueError, match="1"):
        check_pdf_pages([*rows[1:], ({"page": 1, "ocr": True}, "只有 OCR")])


def test_sample_rejects_mixed_screens_and_misplaced_anchors() -> None:
    """仅有四个块还不够，截图、字段及关联页内位置都要对得上。"""
    from verify_control_samples import check_pdf_screens

    samples = ["所属部门\t产品质量部", "全部分类\n深圳蓝凌\n广州蓝凌", "我的文件\n待我审的", "版本号\tV1.0"]
    rows: list[tuple[dict[str, object], str]] = [
        ({"page": 19, "panel": i, "screen_count": 4, "layout_type": "image_panel",
          "ocr": True, "figure_jpeg": "image", "parent_id": i, "coordinate_system": "page_ratio",
          "boxes": [[x, y, x + 0.3, y + 0.3]]}, text)
        for i, (text, (x, y)) in enumerate(zip(samples, [(0.1, 0.1), (0.6, 0.1), (0.1, 0.6), (0.6, 0.6)],
                                                strict=True), 1)
    ]
    check_pdf_screens(rows)
    with pytest.raises(ValueError, match="19"):
        check_pdf_screens(rows[:3])
    with pytest.raises(ValueError, match="19"):
        check_pdf_screens([(rows[0][0], samples[1]), *rows[1:]])
    with pytest.raises(ValueError, match="19"):
        check_pdf_screens([rows[0], ({**rows[1][0], "boxes": rows[0][0]["boxes"]}, samples[1]), *rows[2:]])
