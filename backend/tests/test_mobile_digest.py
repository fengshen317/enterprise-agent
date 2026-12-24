"""手机简报和分段回归。"""

from unittest.mock import AsyncMock

import pytest

from app.channels.crypto import ChannelCrypto
from app.channels.send_error import ChannelSendError
from app.channels.wechat_text import mobile_digest, split_wechat_text
from tests.test_wechat_channel import FakeILink, MemoryStore, _account, _handler, _settings


def test_digest() -> None:
    """保留标题且只在末尾出现一次报告地址。"""
    link = "https://example.org/chat/1"
    body = "## **今日**\n[新闻](https://a.com)\n来源：https://b.com\n" + "第二段。" * 200
    result = mobile_digest(body, link, 160)
    assert result.startswith("今日\n新闻")
    assert len(result) <= 160 and result.count("https://") == 1 and result.endswith(link)
    assert "来源：" not in result


def test_sentence() -> None:
    """优先在句末截断，拼接结果不丢字。"""
    body = "今天情况良好。接下来有一件事需要说明。"
    parts = split_wechat_text(body, 10)
    assert parts[0] == "今天情况良好。" and "".join(parts) == body

@pytest.mark.asyncio
@pytest.mark.parametrize(("retryable", "attempts"), [(True, 3), (False, 1)])
async def test_retries_only_failed_part(monkeypatch: pytest.MonkeyPatch, retryable: bool, attempts: int) -> None:
    """第二段失败时不重复第一段，永久拒绝不重试。"""
    store = MemoryStore(ChannelCrypto(_settings()))
    transport = FakeILink()
    handler, _ = _handler(store, transport)
    limit = handler.settings.ilink_message_chunk_characters
    first = "甲" * limit
    failure = ChannelSendError("send_failed", retryable=retryable)
    send = AsyncMock(side_effect=[None, failure, failure, failure])
    monkeypatch.setattr(transport, "send_text", send)
    assert not await handler.send_text(_account(), "peer", "token", first + "乙", run_id=None)
    assert [call.args[-1] for call in send.await_args_list] == [first, *(["乙"] * attempts)]
    assert len(store.outbounds) == 1
