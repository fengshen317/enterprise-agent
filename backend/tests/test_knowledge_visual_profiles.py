"""视觉解析档案的输入边界。"""

import pytest
from pydantic import ValidationError

from app.schemas.knowledge_visual_profiles import VisualProfileDraft


def test_visual_profile_url_accepts_parse_endpoint_and_removes_trailing_slash() -> None:
    """保留服务解析路径，同时规范化末尾斜线。"""
    profile = VisualProfileDraft(
        url="http://vision-service:38650/parse/", model="PP-OCRv5_mobile", revision="2026-12",
    )

    assert profile.url == "http://vision-service:38650/parse"


@pytest.mark.parametrize("url", [
    "http://user:password@vision-service/parse",
    "http://vision-service/parse?token=secret",
    "http://vision-service/parse#fragment",
    "file:///tmp/model",
])
def test_visual_profile_rejects_credentials_query_fragment_and_non_http(url: str) -> None:
    """拒绝会把凭据或不受支持协议写入管理档案的地址。"""
    with pytest.raises(ValidationError):
        VisualProfileDraft(url=url, model="model", revision="1")


def test_visual_profile_requires_a_model_identity() -> None:
    """任务快照必须能区分实际使用的模型修订。"""
    with pytest.raises(ValidationError):
        VisualProfileDraft(url="http://vision-service/parse", model=" ", revision="1")
