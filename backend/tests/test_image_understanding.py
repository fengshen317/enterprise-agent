"""图文解析只采用明确绑定且通过结构校验的输出。"""

from pathlib import Path
from time import monotonic

import httpx
import pytest
from PIL import Image
from pydantic import SecretStr

from app.services.image_understanding import ImagePolicy, understand
from app.services.model_discovery import MediaDraft


def test_read_image(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """校验模型、凭据和原文与描述的分离。"""
    image = tmp_path / "page.png"
    Image.new("RGB", (40, 80)).save(image)
    calls = []

    def respond(request: httpx.Request) -> httpx.Response:
        """模拟兼容服务，避免测试资料外发。"""
        calls.append(request)
        assert request.headers["authorization"] == "Bearer example"
        assert request.url.path == "/v1/chat/completions"
        return httpx.Response(
            200, json={"choices": [{"message": {"content": '{"text":"表格","description":"折线图"}'}}]}
        )

    monkeypatch.setattr(httpx.Client, "_transport_for_url", lambda *_: httpx.MockTransport(respond))
    model = MediaDraft(url="https://example.org/v1", kind="多模态", model="vision", api_key=SecretStr("example"))
    result = understand(image, ImagePolicy(mode="deep"), model, monotonic() + 20)
    assert result.text == "表格"
    assert result.description == "折线图"
    assert len(calls) == 1
