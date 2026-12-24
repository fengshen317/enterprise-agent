"""把模型 Markdown 收成适合微信阅读的纯文本。"""

from __future__ import annotations

import re

_FENCE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)
_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+", re.MULTILINE)
_BOLD = re.compile(r"(\*\*|__)(.+?)\1")
_ITALIC = re.compile(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)")
_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]+\)")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_PLAIN_URL = re.compile(r"https?://[^\s<>()（）\u3000，。；！？、]+")
_TABLE_SPLIT = re.compile(r"^\s*\|?(?:\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?\s*$", re.MULTILINE)


def markdown_to_plain(markdown: str) -> str:
    """去掉标题和强调，保留代码、链接和表格的可读形式。

    Args:
        markdown: 模型原文。

    Returns:
        纯文本。
    """
    text = markdown.replace("\r\n", "\n")
    text = _FENCE.sub(lambda match: "\n" + match.group(1).strip("\n") + "\n", text)
    text = _IMAGE.sub(lambda match: match.group(1), text)
    text = _LINK.sub(lambda match: f"{match.group(1)}（{match.group(2)}）", text)
    text = _HEADING.sub("", text)
    text = _BOLD.sub(lambda match: match.group(2), text)
    text = _ITALIC.sub(lambda match: match.group(1), text)
    text = _TABLE_SPLIT.sub("", text)
    lines = [_table_line(line) for line in text.split("\n")]
    compact = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", compact).strip()


def reply_preview(markdown: str, *, preview_characters: int, page_url: str) -> str:
    """为有被动回复条数限制的渠道保留预览及完整对话链接。

    Args:
        markdown: 模型原文。
        preview_characters: 消息里保留的最大正文字数。
        page_url: 网页对话地址。

    Returns:
        可直接发送的文本。
    """
    plain = markdown_to_plain(markdown)
    if not plain:
        return ""
    if len(plain) <= preview_characters:
        return plain
    cut = plain.rfind("\n", 0, preview_characters)
    if cut < preview_characters // 2:
        cut = preview_characters
    head = plain[:cut].rstrip()
    return f"{head}\n\n内容较长，完整回答见：{page_url}"


def split_wechat_text(text: str, limit: int) -> list[str]:
    """按微信单条字符上限切分正文，尽量保留完整行和链接。

    Args:
        text: 完整纯文本。
        limit: 单条消息的最大字符数。

    Returns:
        按原顺序排列的消息，拼接后等于原文。
    """
    parts: list[str] = []
    start = 0
    limit = max(1, limit)
    links = _PLAIN_URL.finditer(text)
    link = next(links, None)
    while len(text) - start > limit:
        end = start + limit
        newline = text.rfind("\n", start + limit // 2, end)
        if newline >= 0:
            end = newline + 1
        else:
            boundary = max(text.rfind(mark, start + limit // 2, end) for mark in "。！？；")
            if boundary >= 0:
                end = boundary + 1
        while link is not None and link.end() <= end:
            link = next(links, None)
        if link is not None and start < link.start() < end and link.end() - link.start() <= limit:
            # 单条消息能放下的链接整体移到下一条，避免手机只能点开半个地址。
            end = link.start()
        parts.append(text[start:end])
        start = end
    if start < len(text):
        parts.append(text[start:])
    return parts


def progress_label(tool_name: str | None) -> str:
    """把正在执行的工具说成一句短进度。

    Args:
        tool_name: 工具标识；没有工具时为空。

    Returns:
        发给微信的进度句。
    """
    if not tool_name:
        return "仍在处理…"
    lowered = tool_name.lower()
    if "knowledge" in lowered:
        return "正在查知识库…"
    if "web_search" in lowered or "tavily" in lowered:
        return "正在联网搜索…"
    if "schedule" in lowered:
        return "正在处理定时任务…"
    return f"正在调用 {tool_name}…"


def _table_line(line: str) -> str:
    """把一行 Markdown 表格收成用顿号隔开的单元格。

    Args:
        line: 单行文本。

    Returns:
        普通文本行。
    """
    stripped = line.strip()
    if stripped.startswith("|") and stripped.endswith("|") and stripped.count("|") >= 2:
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        cells = [cell for cell in cells if cell and not re.fullmatch(r":?-{3,}:?", cell)]
        if cells:
            return "、".join(cells)
    return line


def mobile_digest(body: str, url: str, limit: int, *, plain_text: bool = False) -> str:
    """手机只展示简报要点，原始来源保留在网页会话里。"""
    plain = body if plain_text else markdown_to_plain(_LINK.sub(r"\1", _IMAGE.sub(r"\1", body)))
    plain = re.sub(r"https?://[^\s，。；！？]+", "", plain, flags=re.I)
    plain = re.sub(r"(?:来源|原文|链接|详情|阅读原文|查看原文|原文链接)[：: ]*(?=\n|$)", "", plain)
    lines = [line.strip(" \t·|<>") for line in plain.splitlines()]
    summary = "\n".join(line for line in lines if line and not re.fullmatch(
        r"(?:来源|原文|链接|详情|阅读原文|查看原文|参考链接|原文链接)?[：:、.\-• （）()]*", line
    )) or "简报已生成"
    footer = f"\n\n查看完整报告：{url}"
    available = limit - len(footer)
    if available <= 1:
        return "请在工作台查看完整报告"[:max(0, limit)]
    if len(summary) > available:
        summary = split_wechat_text(summary, available - 1)[0].rstrip() + "…"
    return summary + footer
