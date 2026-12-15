"""用生成的几何图验证分区和方向，避免依赖企业样本文件。"""

from PIL import Image, ImageDraw

from app.services.knowledge_regions import PdfBounds, detect_grid, flow_panels


def test_visible_image_bounds() -> None:
    """只允许正向、可见且足够大的图，坐标按裁剪框和左上角换算。"""
    bounds = PdfBounds((10, 20, 410, 620))
    for matrix in ([200, 0, 0, 120, 110, 200], [20, 0, 0, 10, 10, 20],
                   [200, 1, 0, 200, 20, 1], [200, 0, 0, 80, 600, 40]):
        bounds.visit(b"Do", [], matrix, [])
    assert bounds.regions == [(0.25, 0.5, 0.75, 0.7)]


def test_grid_excludes_controls_and_merged_tail() -> None:
    """带工具栏、底部合并按钮的表格只保留可确定边界的网格。"""
    image = Image.new("RGB", (800, 400), "white")
    pen = ImageDraw.Draw(image)
    pen.rectangle((0, 0, 799, 20), fill="navy")
    for x in [100, 250, 400, 700]:
        pen.line((x, 80, x, 380 if x in (100, 700) else 320), fill="#ccc")
    for y in [80, 140, 200, 260, 320, 380]:
        pen.line((100, y, 700, y), fill="#ccc")
    grid = detect_grid(image)
    assert grid and (grid.rows, grid.columns) == (4, 3)
    assert grid.box == (100, 80, 701, 321)
    assert not flow_panels(image)
    assert detect_grid(Image.new("RGB", image.size, "white")) is None


def test_flow_separates_actions_and_crosses() -> None:
    """两个独立小图中，垂直实线和撤回虚线有方向，叉号阻断的位置不能连线。"""
    image = Image.new("RGB", (640, 260), "white")
    pen = ImageDraw.Draw(image)
    for x in (66, 402):
        for y in (44, 178):
            pen.rectangle((x, y, x + 150, y + 40), outline="navy", width=2)
    pen.line((141, 90, 141, 173), fill="black", width=2)
    pen.line([(136, 165), (141, 173), (146, 165)], fill="black", width=2)
    for y in range(64, 199, 8):
        pen.line((254, y, 254, y + 5), fill="black", width=2)
    for y in (64, 198):
        pen.line((216, y, 254, y), fill="black", width=2)
    pen.line([(227, 59), (219, 64), (227, 69)], fill="black", width=2)
    pen.line((463, 117, 491, 145), fill="grey", width=5)
    pen.line((491, 117, 463, 145), fill="grey", width=5)
    panels = flow_panels(image)
    assert [len(p.nodes) for p in panels] == [2, 2]
    assert {(a, b) for a, b in panels[0].edges} == {(0, 1), (1, 0)}
    assert not panels[1].edges

def test_table_rejects_text_in_empty_control() -> None:
    """白底输入框不应继承上一行的内容，浅色字体和有色图标仍按有内容处理。"""
    image = Image.new("RGB", (500, 220), "white")
    pen = ImageDraw.Draw(image)
    for x in [40, 160, 290, 440]:
        pen.line((x, 20, x, 200), fill="#ccc")
    for y in [20, 80, 140, 200]:
        pen.line((40, y, 440, y), fill="#ccc")
    pen.rectangle((174, 89, 275, 130), outline="#ccc")
    pen.rectangle((174, 149, 275, 190), outline="#ccc")
    pen.rectangle((198, 160, 206, 176), fill="#ccc")
    pen.rectangle((58, 100, 65, 116), fill="yellow")
    grid = detect_grid(image)
    assert grid
    assert (1, 1) in grid.blank
    assert (2, 1) not in grid.blank
    assert (1, 0) not in grid.blank

def test_focused_regions_require_two_closed_boxes() -> None:
    """红色强调线、实心色块和只有半边的方框不应当作截图标注。"""
    from app.services.knowledge_regions import marked_boxes

    image = Image.new("RGB", (560, 420), "white")
    pen = ImageDraw.Draw(image)
    pen.line((65, 22, 429, 22), fill="red", width=4)
    pen.rectangle((45, 62, 196, 128), outline="#fe5555", width=4)
    pen.rectangle((220, 170, 400, 228), fill="#ee3333")
    pen.line([(420, 270), (540, 270), (540, 340), (420, 340)], fill="#ee3333", width=4)
    assert not marked_boxes(image)
    pen.rectangle((58, 308, 200, 370), outline="#ee3333", width=5)
    boxes = marked_boxes(image)
    assert len(boxes) == 2
    assert boxes[0][:2] == (45, 62) and boxes[1][:2] == (58, 308)


def test_parallel_images_require_crossed_lines() -> None:
    """多图共页不等于串栏，行号、图片方向与空隙必须一致。"""
    from app.services.knowledge_regions import parallel_images

    left = (0.1, 0.1, 0.48, 0.8)
    right = (0.5, 0.11, 0.9, 0.8)
    words = [(i, [x, y, x + 0.04, y + 0.03]) for i, y in enumerate((0.2, 0.3)) for x in (0.2, 0.7)]
    assert parallel_images([right, left], words) == [left, right]
    assert not parallel_images([right, left], words[:2])
    assert not parallel_images([right, left], [(i, box) for i, (_, box) in enumerate(words)])
    assert not parallel_images([(0.41, 0.1, 0.96, 0.8), left], words)
    assert not parallel_images([(0.1, 0.82, 0.48, 0.95), left], words)
    assert not parallel_images([left, right], [*words, (3, [0.0, 0.5, 0.03, 0.55])])


def test_screen_rows_group_fields_and_reject_poor_results() -> None:
    """同一高度的字段和值按坐标排序，不能合并两行或接受乱码占多数的截图。"""
    from app.services.knowledge_regions import screen_rows

    parts = [(150, 32, "产品质量部"), (10, 30, "所属部门"), (10, 56, "生效时间"), (10, 85, "失效时间")]
    tsv = "\n".join(f"5\t1\t{i}\t1\t1\t1\t{x}\t{y}\t70\t16\t91\t{word}"
                    for i, (x, y, word) in enumerate(parts))
    assert screen_rows(tsv) == ["所属部门\t产品质量部", "生效时间", "失效时间"]
    assert not screen_rows(tsv.replace("\t91\t", "\t35\t"))
    assert not screen_rows("5\t1\t2")


def test_small_screen_text_uses_bounded_scale() -> None:
    """小尺寸字段更需要放大，限制倍数避免局部 OCR 过度占用内存。"""
    from app.services.knowledge_regions import screen_scale

    def scale(height: int) -> float:
        """构造一行可见文本。"""
        return screen_scale(f"5\t1\t1\t1\t1\t1\t12\t60\t85\t{height}\t79\t按钮")

    assert scale(6) == 2
    assert scale(13) == 1.6
    assert scale(29) == 1.5


def test_screen_icons_need_pixel_or_margin_evidence() -> None:
    """同样的识别文字只对照颜色和位置标注图标，不猜测普通文字的前缀。"""
    from app.services.knowledge_regions import screen_rows

    crop = Image.new("RGB", (320, 460), "white")
    ImageDraw.Draw(crop).rectangle((10, 100, 35, 125), fill="#1364ce")
    tsv = "\n".join([
        "5\t1\t1\t1\t1\t1\t10\t100\t26\t26\t92\tGy",
        "5\t1\t1\t1\t1\t2\t55\t105\t90\t15\t90\t查看状态",
        "5\t1\t2\t1\t1\t1\t10\t150\t26\t26\t91\t国",
        "5\t1\t2\t1\t1\t2\t55\t155\t90\t15\t86\t际贸易",
        "5\t1\t3\t1\t1\t1\t10\t200\t70\t16\t94\t信息",
        "5\t1\t4\t1\t1\t1\t123\t436\t16\t16\t92\t口",
        "5\t1\t5\t1\t1\t1\t234\t435\t16\t16\t92\t3",
        "5\t1\t6\t1\t1\t1\t50\t443\t13\t1\t94\t一",
    ])
    icons: list[tuple[str, str]] = []
    rows = screen_rows(tsv, image=crop, icons=icons)
    assert rows == ["Gy 查看状态", "国 际贸易", "信息", "一\t口\t3"]
    assert icons == [("Gy 查看状态", "Gy"), ("一", "一"), ("口", "口")]
