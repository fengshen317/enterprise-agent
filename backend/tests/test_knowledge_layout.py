"""验证分块与原始版面的对应关系。"""

from app.services.knowledge_layout import PageLayout, read_layout
from app.services.knowledge_parsing import _pdf_sections


def test_toc_entries() -> None:
    """目录按章保留标题和页码。"""
    chunks = list(_pdf_sections("目录\n第一章 目的......1\n（一） 介绍……2\n第二章 规则......3", {"page": 2}))
    assert [c.text for c in chunks] == ["目录\n第一章 目的\t1\n（一） 介绍\t2", "第二章 规则\t3"]


def test_reading_order_and_unique_anchor() -> None:
    """左右栏按布局顺序组装，重复词不可单独定位。"""
    lines = ["左一", "左二", "右一", "右二"]
    xml = (
        '<page width="100" height="100">'
        + "".join(
            f'<line><word xMin="10" yMin="{i}" xMax="20" yMax="{i + 1}">{s}</word></line>' for i, s in enumerate(lines)
        )
        + "</page>"
    )
    layout = read_layout(xml.encode())[0]
    assert layout.order("左一\n右一\n左二\n右二") == "\n".join(lines)
    assert layout.order("左一\n缺失") == "左一\n缺失"
    assert layout.boxes("左一左二") == [[0.1, 0, 0.2, 0.01], [0.1, 0.01, 0.2, 0.02]]
    assert not layout.boxes("一")


def test_ocr_boxes() -> None:
    """同一次识别产生的词框按行合并。"""
    layout = PageLayout.from_tsv("1 1 0 0 0 0 0 0 100 100 -1\n5 1 1 1 1 1 5 10 20 10 99 测试".replace(" ", "\t"))
    assert layout.boxes("测试") == [[0.05, 0.1, 0.25, 0.2]]


def test_toc_ocr_duplicate() -> None:
    """目录引导点误读不重复入库，新增的插图文字仍保留。"""
    from app.services.knowledge_parsing import _ocr_new_lines

    assert _ocr_new_lines("第一章 目的 ecccce1\n图示说明", "目录\n第一章 目的......1\n第二章 规则......3") == [
        "图示说明"
    ]


def test_missing_layout_and_vision_fallback() -> None:
    """没有版面或使用模型改写时，保留页级位置。"""
    from app.services.knowledge_parsing import _located, _pdf_sections

    layout = PageLayout(10, 10, [[("段落", 1, 1, 8, 4)]])
    position = {"page": 1, "ocr_source": "vision"}
    assert list(_located(_pdf_sections("段落", position), layout))[0].positions == [position]
    assert list(_located(_pdf_sections("段落", {"page": 1}), None))[0].positions == [{"page": 1}]
