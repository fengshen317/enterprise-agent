"""图文解析只采用明确绑定且通过结构校验的输出。"""

from pathlib import Path
from time import monotonic

import httpx
import pytest
from PIL import Image
from pydantic import SecretStr

from app.services.image_understanding import ImagePolicy, ImageRuntime, understand
from app.services.knowledge_parsing import KnowledgeParsingError, _OcrCommands, _review_image
from app.services.model_discovery import MediaDraft, ModelOption, _kind, parsing_defaults


def test_legacy_image_defaults() -> None:
    """历史绘图档案和用途不匹配的旧引用不应阻塞可用多模态模型。"""
    defaults = {"ocr": "old", "vision": "q", "multimodal": "q", "rerank": "r"}
    options = [ModelOption(id="q", name="Qwen", roles=["multimodal"])]
    assert parsing_defaults(defaults, options) == {"multimodal": "q", "rerank": "r"}
    assert defaults["ocr"] == "old"


def test_unified_visual_roles() -> None:
    """旧库绑定优先于企业默认，智能复核允许专用 OCR 覆盖视觉回退。"""
    policy = ImagePolicy(mode="smart", multimodal="a" * 32)
    policy.resolve_defaults({"vision": "b" * 32})
    assert policy.vision == "a" * 32 and policy.multimodal is None
    visual = MediaDraft(url="https://example.org/v1", kind="视觉", model="vl")
    runtime = ImageRuntime(policy=policy, vision=visual)
    assert runtime.choose("", False) == visual
    runtime.ocr = visual.model_copy(update={"kind": "OCR", "model": "ocr"})
    assert runtime.choose("", False) == runtime.ocr
    assert runtime.choose("", True, table_detected=True) == visual


def test_image_direction() -> None:
    """图像输出不能证明支持读图。"""
    assert _kind({}, "openai/gpt-image-2") == ("图像生成", True)
    assert _kind({"input_modalities": ["text"], "output_modalities": ["image"]}, "demo") == ("图像生成", False)
    assert _kind({"input_modalities": ["text", "image"], "output_modalities": ["text"]}, "demo") == ("多模态", False)


def test_visual_fallback(tmp_path: Path) -> None:
    """已配置的绘图模型在智能模式保留 OCR，深度模式需要管理员纠正配置。"""
    model = MediaDraft(url="https://example.org/v1", kind="视觉", model="gpt-image-2", api_key=SecretStr("example"))
    smart = ImageRuntime(policy=ImagePolicy(mode="smart"), vision=model)
    commands = _OcrCommands("", "", "", smart)
    for _ in range(3):
        assert _review_image(commands, tmp_path / "image.png", "正文", True, monotonic() + 1)[1] == ""
    assert commands.failures == {(model.url, model.model): 2}
    assert commands.fallback == {"vision"}
    compatible = model.model_copy(update={"model": "qwen-vl"})
    bound = ImageRuntime(policy=smart.policy, ocr=model, multimodal=compatible)
    assert bound.choose("", True) == compatible
    expired = _OcrCommands("", "", "", bound, visual_seconds=999)
    _review_image(expired, tmp_path / "missing.png", "正文", True, monotonic() + 1)
    assert expired.fallback == {"budget"} and not expired.failures
    deep = ImageRuntime(policy=ImagePolicy(mode="deep"), vision=model)
    with pytest.raises(KnowledgeParsingError, match="绘图模型"):
        _review_image(_OcrCommands("", "", "", deep), tmp_path / "image.png", "正文", True, monotonic() + 1)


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
    result = understand(image, ImagePolicy(mode="deep"), model, monotonic() + 20, "审批流程图")
    assert "审批流程图" in calls[0].content.decode() and "edges" in calls[0].content.decode()
    assert result.text == "表格"
    assert result.description == "折线图"
    assert len(calls) == 1

    ocr = MediaDraft(url=model.url, kind="OCR", model="ocr", api_key=model.api_key)
    runtime = ImageRuntime(policy=ImagePolicy(mode="smart"), vision=model, ocr=ocr)
    assert runtime.choose("", False) == ocr
    assert runtime.choose("正常文字" * 20, True) is None
    assert runtime.choose("审批流程图", True) == model
    assert runtime.choose("提交 → 审批 → 归档", True) == model
    assert runtime.choose("eA SOL\nTale 口在网站状态所有人不可将由\narea\nERIN AZO", True) == ocr
    assert runtime.choose("正常文字" * 20, True, "模块设计图") == model
    assert runtime.choose("The quick brown fox jumps over the lazy dog", True) is None
    assert ImageRuntime(policy=ImagePolicy(), ocr=ocr).choose("", True) is None
    def transcribe(request: httpx.Request) -> httpx.Response:
        """兼容仅能直接返回纯文字的 OCR。"""
        return httpx.Response(200, json={"choices": [{"message": {"content": "扫描原文"}}]})

    monkeypatch.setattr(httpx.Client, "_transport_for_url", lambda *_: httpx.MockTransport(transcribe))
    assert understand(image, ImagePolicy(mode="smart"), ocr, monotonic() + 20).text == "扫描原文"


def test_flow_evidence() -> None:
    """节点和条件须来自转录，审批表行不能作为连线。"""
    from app.services.image_understanding import Transcription

    result = Transcription.model_validate({
        "text": "提交\n审核\n通过\n归档", "figure_type": "flowchart",
        "edges": [{"source": "审核", "target": "归档", "condition": "通过"},
                  {"source": "归档", "target": "虚构节点"}],
    })
    assert result.relations() == ["审核 → 归档（通过）"]
    result.figure_type = "steps"
    assert not result.relations()


@pytest.mark.asyncio
async def test_chunk_image_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    """权限拒绝和批次更换时不读取图片字段。"""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    from uuid import uuid4

    from app.core.errors import ApplicationError
    from app.schemas.auth import ResourceScope
    from app.services.knowledge import KnowledgeService

    scope = ResourceScope(user_id=uuid4(), workspace_id=uuid4())
    run_id, doc_id = uuid4(), uuid4()
    session = AsyncMock()
    session.scalar.return_value = "/9j/"
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = session
    service = KnowledgeService(factory, MagicMock(), None)
    doc = SimpleNamespace(active_run_id=run_id, kb_id=uuid4(), status="ready")
    monkeypatch.setattr(service, "_role", AsyncMock())
    monkeypatch.setattr(service, "_document", AsyncMock(return_value=doc))
    monkeypatch.setattr(service, "_kb", AsyncMock(return_value=SimpleNamespace(backend="native", status="ready")))
    check = AsyncMock(side_effect=ApplicationError("DENIED", "拒绝", 403))
    monkeypatch.setattr(service, "_require_document_read", check)
    with pytest.raises(ApplicationError, match="拒绝"):
        await service.chunk_figure(scope, doc_id, run_id, 0)
    check.side_effect = None
    with pytest.raises(ApplicationError, match="已失效"):
        await service.chunk_figure(scope, doc_id, uuid4(), 0)
    session.scalar.assert_not_awaited()
    assert await service.chunk_figure(scope, doc_id, run_id, 0) == b"\xff\xd8\xff"
