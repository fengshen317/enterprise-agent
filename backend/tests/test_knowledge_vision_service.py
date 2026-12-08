"""视觉服务的长图切段和原图坐标测试，不加载模型权重。"""

from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from vision_service import server


def _three_panels() -> Image.Image:
    """构造有两处全宽色带结束的拼接长图。"""
    image = Image.new("RGB", (800, 1500), "white")
    image.paste((0, 90, 180), (0, 400, 800, 500))
    image.paste((0, 90, 180), (0, 900, 800, 1000))
    return image


def test_split_panels_keeps_physical_page_coordinates() -> None:
    """三张拼接图返回三个区域，不产生虚构的 PDF 页号。"""
    assert server.split_panels(_three_panels()) == [(0, 500), (500, 1000), (1000, 1500)]


def test_parse_image_offsets_region_boxes(monkeypatch: pytest.MonkeyPatch) -> None:
    """模型按裁图片段返回局部框，服务将其换算回整页坐标。"""

    class Model:
        """仅提供视觉服务读取的模型结果契约。"""

        def predict(self, input: str) -> list[SimpleNamespace]:
            """逐个面板生成可见文字，不依赖外部模型。"""
            panel = int(Path(input).stem.split("-")[-1])
            return [SimpleNamespace(json={"res": {
                "rec_texts": [f"第{panel}段正文"], "rec_scores": [0.99],
                "rec_boxes": [[40, 50, 240, 80]],
            }})]

    image = _three_panels()
    image.paste((0, 0, 0), (40, 50, 240, 80))
    image.paste((0, 0, 0), (40, 550, 240, 580))
    image.paste((0, 0, 0), (40, 1050, 240, 1080))
    monkeypatch.setattr(server, "_model", Model)
    result = server.parse_image(image)
    regions = result["regions"]
    assert isinstance(regions, list)
    assert [(item["panel"], item["bbox"]) for item in regions] == [
        (1, [40, 50, 240, 80]), (2, [40, 550, 240, 580]), (3, [40, 1050, 240, 1080]),
    ]
