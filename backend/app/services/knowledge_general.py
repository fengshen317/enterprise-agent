"""通用分块的软预算。词表随镜像交付，解析过程中不联网取词表。"""

import os
import re
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path

import tiktoken
from tiktoken.load import load_tiktoken_bpe

_VOCAB_HASH = "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"
# cl100k_base 的预切词规则来自 tiktoken_ext.openai_public。
_PATTERN = (
    r"'(?i:[sdmt]|ll|ve|re)|[^\r\n\p{L}\p{N}]?+\p{L}++|\p{N}{1,3}+|"
    r" ?[^\s\p{L}\p{N}]++[\r\n]*+|\s++$|\s*[\r\n]|\s+(?!\S)|\s"
)
_SENTENCES = re.compile(r"(?<=[。！？；!?;\n])|(?<=\.)\s+(?=[A-Z])")


def assets() -> Path:
    """只允许部署方提供模型目录，不从用户输入解析地址。"""
    return Path(os.environ.get("EA_DEEPDOC_DIR", "/opt/sequence/deepdoc"))


@lru_cache(maxsize=1)
def _encoding() -> tiktoken.Encoding:
    """使用本地固定词表，避免特殊标记语法影响正文。"""
    path = assets() / "cl100k_base.tiktoken"
    if not path.is_file():
        raise ValueError("未安装通用分块词表")
    return tiktoken.Encoding(
        name="sequence_cl100k",
        pat_str=_PATTERN,
        special_tokens={},
        mergeable_ranks=load_tiktoken_bpe(str(path), expected_hash=_VOCAB_HASH),
    )


def tokens(text: str) -> int:
    """正文不允许被解释为控制符。"""
    return len(_encoding().encode_ordinary(text))


def suffix(text: str, budget: int) -> str:
    """基于完整字符取上一块末尾，避免直接解码半个汉字的 Token。"""
    low, high = 0, len(text)
    while low < high:
        mid = (low + high) // 2
        if tokens(text[mid:]) > budget:
            low = mid + 1
        else:
            high = mid
    return text[low:].strip()


def sentences(text: str, target: int) -> Iterator[str]:
    """超出软目标的段落按完整句合并，单个长句交给原字符上限兜底。"""
    start = size = 0
    for match in _SENTENCES.finditer(text):
        end = match.start()
        if end <= start:
            continue
        size = tokens(text[start:end])
        if size >= target:
            yield text[start:end]
            start = end
    if start < len(text):
        yield text[start:]
