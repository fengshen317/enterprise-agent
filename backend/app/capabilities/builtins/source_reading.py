"""公开网页和 GitHub 源码工具，正文与可验证来源一起进入模型上下文。"""

from __future__ import annotations

import base64
import binascii
import json
import re
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote, urlencode, urljoin

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.capabilities.spec import ToolContext, ToolSpec
from app.core.config import Settings
from app.core.errors import ApplicationError
from app.services.public_http import SOURCE_TIMEOUT, fetch_public, public_url


class WebPageArgs(BaseModel):
    """按字符分页，长文章可继续读取而不重复占满上下文。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    url: str = Field(min_length=1, max_length=2000, description="需要读取正文的公开 HTTPS 原文链接")
    offset: int = Field(default=0, ge=0, le=2_000_000)
    max_chars: int = Field(default=12000, ge=100, le=20000)


class GitHubArgs(BaseModel):
    """仓库、目录与版本分开传递，避免分支名含斜杠时发生歧义。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    repository: str = Field(
        max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*$",
        description="GitHub 公开仓库 owner/repo，例如 deepseek-ai/deepseek-harness",
    )
    path: str = Field(default="", max_length=1000, description="仓库内相对路径；浏览根目录时留空")
    ref: str = Field(default="", max_length=200, description="分支、标签或完整 commit；留空使用默认分支")

    @field_validator("path", "ref")
    @classmethod
    def validate_path(cls, value: str) -> str:
        """拒绝路径穿越和控制字符，保持生成的 API 路由明确。"""
        if value.startswith("/") or "\\" in value or any(ord(char) < 32 for char in value):
            raise ValueError("请提供仓库内的相对路径或有效版本")
        if any(part in {".", ".."} for part in value.split("/")):
            raise ValueError("路径与版本不能包含 . 或 .. 段")
        return value


class GitHubListArgs(GitHubArgs):
    """单层目录分页；明确标记 GitHub 的每目录 1000 项上限。"""

    offset: int = Field(default=0, ge=0, le=1000)
    limit: int = Field(default=100, ge=1, le=200)


class GitHubReadArgs(GitHubArgs):
    """按行读取文本文件，支持稳定 commit 上的后续分页。"""

    path: str = Field(min_length=1, max_length=1000, description="需要读取的具体源码或文档路径")
    start_line: int = Field(default=1, ge=1, le=1_000_000)
    max_lines: int = Field(default=200, ge=1, le=300)


class _PageText(HTMLParser):
    """保留段落与可跟进链接，丢弃脚本、样式、导航和表单内容。"""

    HIDDEN = {"script", "style", "noscript", "svg", "nav", "form", "header", "footer", "template"}
    BLOCKS = {"p", "div", "article", "section", "h1", "h2", "h3", "h4", "li", "pre", "br", "tr"}

    def __init__(self, url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.url = url
        self.parts: list[str] = []
        self.title: list[str] = []
        self.in_title = False
        self.hidden: list[str] = []
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """只收集静态 HTML 文本，不执行外部页面中的脚本。"""
        if tag in self.HIDDEN:
            self.hidden.append(tag)
        if self.hidden:
            return
        self.in_title = self.in_title or tag == "title"
        if tag in self.BLOCKS:
            self.parts.append("\n")
        if tag == "a" and len(self.links) < 40:
            href = dict(attrs).get("href")
            if href:
                try:
                    link = str(public_url(urljoin(self.url, href)))
                except ApplicationError:
                    return
                if len(link) <= 2000 and link not in self.links:
                    self.links.append(link)

    def handle_endtag(self, tag: str) -> None:
        """在块结束处保留换行，维持正文和代码片段的可读性。"""
        if self.hidden:
            if tag in self.hidden:
                index = len(self.hidden) - 1 - self.hidden[::-1].index(tag)
                del self.hidden[index:]
            return
        if tag == "title":
            self.in_title = False
        if tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        """页面标题单独保存，正文作为不可信资料返回。"""
        if self.hidden:
            return
        if self.in_title:
            self.title.append(data)
        else:
            self.parts.append(data)


async def read_web_page(arguments: WebPageArgs) -> dict[str, object]:
    """读取公开文章或文档的静态正文。

    Args:
        arguments: URL 与正文字符分页参数。

    Returns:
        实际来源、标题、正文片段、可跟进链接与截断信息。
    """
    response = await fetch_public(arguments.url)
    media = response.content_type
    if not (media.startswith("text/") or media in {"application/xhtml+xml", "application/json"}):
        raise ApplicationError("SOURCE_UNSUPPORTED_TYPE", "此工具读取 HTML 或文本；PDF、图片和二进制请使用材料读取能力")
    try:
        content = response.content.decode(response.encoding)
    except (UnicodeError, LookupError) as exc:
        raise ApplicationError("SOURCE_INVALID_TEXT", "页面编码无法解码为文本", 502) from exc
    title, links = "", []
    if media in {"text/html", "application/xhtml+xml"}:
        parser = _PageText(response.url)
        parser.feed(content)
        title = " ".join(" ".join(parser.title).split())[:300]
        content = "\n".join(line.strip() for line in "".join(parser.parts).splitlines() if line.strip())
        links = parser.links
    if not content.strip():
        raise ApplicationError("SOURCE_EMPTY_TEXT", "页面没有可读取的静态正文，可能需要登录或 JavaScript 渲染", 502)
    end = min(len(content), arguments.offset + arguments.max_chars)
    return {
        "url": response.url, "title": title, "content": content[arguments.offset:end], "links": links,
        "offset": arguments.offset, "total_chars": len(content), "truncated": end < len(content),
        "next_offset": end if end < len(content) else None,
    }


async def _github_json(url: str) -> Any:
    """只向固定 GitHub API 发起请求并校验 JSON 格式。"""
    response = await fetch_public(url, github_api=True)
    try:
        return json.loads(response.content)
    except (ValueError, UnicodeError) as exc:
        raise ApplicationError("SOURCE_INVALID_RESPONSE", "GitHub 未返回有效 JSON", 502) from exc


async def _github_content(arguments: GitHubArgs) -> tuple[str, object]:
    """先固定 commit，再读取目录或文件，保证引用和分页不会随分支移动。"""
    base = f"https://api.github.com/repos/{arguments.repository}"
    sha = arguments.ref
    if re.fullmatch(r"[a-fA-F0-9]{40}", sha) is None:
        if sha:
            commit = await _github_json(f"{base}/commits/{quote(sha, safe='')}?per_page=1")
        else:
            commits = await _github_json(f"{base}/commits?per_page=1")
            commit = commits[0] if isinstance(commits, list) and commits else None
        sha = str(commit.get("sha", "")) if isinstance(commit, dict) else ""
        if re.fullmatch(r"[a-fA-F0-9]{40}", sha) is None:
            raise ApplicationError("SOURCE_INVALID_RESPONSE", "GitHub 未返回可引用的 commit", 502)
    url = f"{base}/contents/{quote(arguments.path, safe='/')}?{urlencode({'ref': sha})}"
    return sha.lower(), await _github_json(url)


async def github_list_files(arguments: GitHubListArgs) -> dict[str, object]:
    """浏览公开仓库的一层目录。

    Args:
        arguments: 仓库、路径、版本与分页。

    Returns:
        固定 commit 下的目录项和截断边界。
    """
    sha, data = await _github_content(arguments)
    if not isinstance(data, list):
        raise ApplicationError("SOURCE_NOT_DIRECTORY", "该路径不是目录，请使用 github_read_file 读取文件")
    items = []
    for item in data:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise ApplicationError("SOURCE_INVALID_RESPONSE", "GitHub 目录项格式异常", 502)
        items.append({"path": item["path"], "type": item.get("type"), "size": item.get("size")})
    end = min(len(items), arguments.offset + arguments.limit)
    return {
        "repository": arguments.repository, "commit": sha, "path": arguments.path,
        "url": f"https://github.com/{arguments.repository}/tree/{sha}/{quote(arguments.path, safe='/')}",
        "entries": items[arguments.offset:end], "returned_count": len(items[arguments.offset:end]),
        "directory_limit_reached": len(items) >= 1000, "truncated": end < len(items) or len(items) >= 1000,
        "next_offset": end if end < len(items) else None,
    }


async def github_read_file(arguments: GitHubReadArgs) -> dict[str, object]:
    """读取公开仓库 UTF-8 文本，并返回稳定的源码行链接。

    Args:
        arguments: 仓库、文件、版本和行分页。

    Returns:
        带行号的源码片段、commit、blob SHA 和后续分页位置。
    """
    sha, data = await _github_content(arguments)
    if not isinstance(data, dict) or data.get("type") != "file" or data.get("submodule_git_url"):
        raise ApplicationError("SOURCE_NOT_FILE", "该路径不是普通文件，请先浏览目录并选择具体文件")
    if data.get("encoding") != "base64" or not isinstance(data.get("content"), str):
        raise ApplicationError("SOURCE_UNSUPPORTED_FILE", "文件可能超过 1 MiB，或 GitHub 未返回可读取的文本")
    try:
        raw = base64.b64decode("".join(data["content"].split()), validate=True)
        content = raw.decode("utf-8-sig")
        if b"\x00" in raw:
            raise ValueError
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise ApplicationError("SOURCE_UNSUPPORTED_FILE", "文件不是可读取的 UTF-8 源码或文档") from exc
    lines = content.splitlines()
    start, end = arguments.start_line - 1, min(len(lines), arguments.start_line - 1 + arguments.max_lines)
    selected: list[str] = []
    chars = 0
    for number in range(start, end):
        line = f"{number + 1}: {lines[number]}"
        if chars + len(line) > 20000:
            if not selected:
                raise ApplicationError("SOURCE_LINE_TOO_LONG", "单行超过 20000 字符，请选择非压缩源码文件")
            break
        selected.append(line)
        chars += len(line) + 1
    next_line = start + len(selected) + 1
    source = f"https://github.com/{arguments.repository}/blob/{sha}/{quote(arguments.path, safe='/')}"
    return {
        "repository": arguments.repository, "path": arguments.path, "commit": sha, "blob_sha": data.get("sha"),
        "url": source + (f"#L{arguments.start_line}-L{next_line - 1}" if selected else ""),
        "content": "\n".join(selected), "start_line": arguments.start_line, "total_lines": len(lines),
        "truncated": next_line <= len(lines), "next_start_line": next_line if next_line <= len(lines) else None,
    }


def source_reading_specs(settings: Settings) -> tuple[ToolSpec, ...]:
    """构造默认可用的公开资料工具，沿用空间策略、只读配额和审计。

    Args:
        settings: 部署的工具调用配额。

    Returns:
        网页正文、GitHub 目录与源码读取工具。
    """
    async def handler(context: ToolContext, arguments: BaseModel) -> object:
        """通过严格参数类型分派，工具不能选择身份或提供认证头。"""
        if isinstance(arguments, WebPageArgs):
            return await read_web_page(arguments)
        if isinstance(arguments, GitHubListArgs):
            return await github_list_files(arguments)
        if isinstance(arguments, GitHubReadArgs):
            return await github_read_file(arguments)
        raise TypeError("公开资料读取参数类型不正确")

    def audit(arguments: BaseModel, result: object) -> dict[str, object]:
        """审计保留来源与分页，不复制整篇文章或整份源码。"""
        data = result if isinstance(result, dict) else {}
        keys = ("url", "repository", "path", "commit", "start_line", "next_start_line", "offset", "truncated")
        return {key: data[key] for key in keys if key in data}

    definitions: tuple[tuple[str, str, str, type[BaseModel]], ...] = (
        (
            "read_web_page", "读取网页正文",
            "读取已知公开 HTTPS 网页、RSS 原文或文档的静态正文，可按 offset 继续读取。", WebPageArgs,
        ),
        (
            "github_list_files", "浏览 GitHub 目录",
            "浏览 GitHub 公开仓库目录，返回 commit；查实现时先定位源码目录。", GitHubListArgs,
        ),
        (
            "github_read_file", "读取 GitHub 源码",
            "读取 GitHub 公开仓库源码或 README，返回 commit 与行号链接；按行分页。", GitHubReadArgs,
        ),
    )
    return tuple(
        ToolSpec(
            key=key, version=1, display_name=name, description=description, args_model=model,
            risk="read", approval="never", timeout_seconds=SOURCE_TIMEOUT * 2 + 5,
            quota_per_run=settings.tool_read_max_calls_per_run, budget_kind="read", handler=handler, audit=audit,
        )
        for key, name, description, model in definitions
    )
