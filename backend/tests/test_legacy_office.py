"""验证知识库旧版 Office 临时转换协议。"""

import asyncio
import subprocess
from pathlib import Path

import pytest

from app.cli.knowledge_preview_converter import convert
from app.services import knowledge_previews as previews
from app.services.knowledge_parsing import native_chunk_strategy


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", [".DOC", ".xls", ".ppt", ".docx", ".pdf"])
async def test_index_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str) -> None:
    """用隔离服务入口验证格式选择、原件不变及任务清理。"""
    original = b"original"
    converted = b"PK\x03\x04converted"
    submit = previews._submit_job

    def render(args: list[str], **kwargs: object) -> None:
        """模拟 Office，检查输入文件和目标格式。"""
        assert Path(args[-1]).read_bytes() == original
        target = args[args.index("--convert-to") + 1]
        assert target == suffix.lower()[1:] + "x"
        (Path(args[-2]) / f"source.{target}").write_bytes(converted)

    def pump(job: Path, extension: str, content: bytes, *, indexing: bool) -> None:
        """提交后立即模拟独立容器领取任务。"""
        submit(job, extension, content, indexing=indexing)
        convert(job, "soffice")
        assert (job / ("source" + extension)).read_bytes() == original

    monkeypatch.setattr(subprocess, "run", render)
    monkeypatch.setattr(previews, "_submit_job", pump)
    filename = "说明书" + suffix
    result = await previews.convert_legacy_office(tmp_path, filename, original)
    if suffix in {".pdf", ".docx"}:
        assert result == (filename, original)
    else:
        assert result == ("说明书" + suffix.lower() + "x", converted)
    assert not await asyncio.to_thread(lambda: list(tmp_path.iterdir()))


@pytest.mark.asyncio
async def test_failed_conversion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """转换服务缺失或失败时提供明确提示并清理临时文件。"""
    with pytest.raises(ValueError, match="未配置"):
        await previews.convert_legacy_office(None, "说明书.doc", b"data")

    def fail(job: Path, target: str) -> bytes | None:
        """模拟转换失败标记。"""
        (job / "failed").touch()
        return read(job, target)

    read = previews._read_job
    monkeypatch.setattr(previews, "_read_job", fail)
    with pytest.raises(ValueError, match="转换失败"):
        await previews.convert_legacy_office(tmp_path, "说明书.doc", b"data")
    assert not await asyncio.to_thread(lambda: list(tmp_path.iterdir()))


@pytest.mark.parametrize("suffix", ["doc", "xls", "ppt"])
def test_legacy_chunk_strategy(suffix: str) -> None:
    """分块明细显示转换方式，同时保留原件格式。"""
    strategy = native_chunk_strategy("说明书." + suffix.upper(), parent_characters=1500)
    assert strategy.format == suffix
    assert suffix.upper() + "X" in strategy.description
    assert ("父块" in strategy.description) == (suffix == "doc")
