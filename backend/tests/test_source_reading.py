"""公开资料读取的网络边界、分页和源码引用回归，不作为真实联网验收。"""

import asyncio
import base64
import json
import socket
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError

from app.capabilities.builtins import source_reading as sources
from app.capabilities.registry import build_default_registry
from app.core.config import Settings
from app.core.errors import ApplicationError
from app.services import public_http
from app.services.agent_assembler import AgentAssembler
from app.services.public_http import MAX_SOURCE_BYTES, PublicResponse, fetch_public, public_ip, public_url

SHA = "a" * 40


def text_response(content: str, media: str = "text/html") -> PublicResponse:
    """构造已通过网络检查的正文，独立测试解析层。"""
    return PublicResponse("https://example.com/article", media, content.encode(), "utf-8")


@pytest.mark.parametrize("url", [
    "http://example.com", "file:///etc/passwd", "https://a:b@example.com", "https://example.com:8080", "",
])
def test_source_url_rejects_credentials_ports_and_non_https(url: str) -> None:
    """调用者不能把来源工具改成携带凭证的任意协议请求。"""
    with pytest.raises(ApplicationError):
        public_url(url)


@pytest.mark.parametrize("ip", [
    "127.0.0.1", "10.0.0.1", "169.254.169.254", "198.18.0.1", "224.0.0.1", "::1", "::ffff:10.0.0.1",
])
async def test_non_public_ip_literals_are_rejected(ip: str) -> None:
    """直接 IP 地址也不能绕过公网检查。"""
    with pytest.raises(ApplicationError, match="非公网"):
        await public_ip(ip)


async def test_mixed_private_dns_is_rejected_and_github_can_be_rechecked(monkeypatch: pytest.MonkeyPatch) -> None:
    """混合私网应答整体拒绝，固定 GitHub 域名只使用公共复核结果。"""
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", AsyncMock(return_value=[
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 443)),
    ]))
    fallback = AsyncMock(return_value="8.8.8.8")
    monkeypatch.setattr(public_http, "_public_dns_ip", fallback)
    with pytest.raises(ApplicationError, match="非公网"):
        await public_ip("example.com")
    assert await public_ip("api.github.com") == "8.8.8.8"
    fallback.assert_awaited_once_with("api.github.com")


async def test_fake_ip_for_public_pages_uses_only_public_dns_result(monkeypatch: pytest.MonkeyPatch) -> None:
    """普通文章域名的 Fake-IP 可恢复，复核不会直接连接代理虚拟地址。"""
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", AsyncMock(return_value=[
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.18.0.1", 443)),
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:2::1", 443, 0, 0)),
    ]))
    fallback = AsyncMock(return_value="8.8.8.8")
    monkeypatch.setattr(public_http, "_public_dns_ip", fallback)
    assert await public_ip("example.com") == "8.8.8.8"
    fallback.assert_awaited_once_with("example.com")


async def test_https_connects_pinned_ip_and_checks_every_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    """HTTP Host/TLS SNI 保留域名，重定向内网时不会发出第二次请求。"""
    requests: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.host == "8.8.8.8"
        assert request.headers["host"] == "example.com"
        assert request.extensions["sni_hostname"] == "example.com"
        return httpx.Response(302, headers={"location": "https://127.0.0.1/private"})

    original = httpx.AsyncClient
    monkeypatch.setattr(public_http.httpx, "AsyncClient", lambda **kwargs: original(
        **kwargs, transport=httpx.MockTransport(upstream),
    ))
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", AsyncMock(return_value=[
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
    ]))
    with pytest.raises(ApplicationError, match="非公网"):
        await fetch_public("https://example.com")
    assert len(requests) == 1


@pytest.mark.parametrize("mode,code", [
    ("large", "SOURCE_TOO_LARGE"), ("missing", "SOURCE_NOT_FOUND"),
    ("limited", "SOURCE_ACCESS_LIMITED"), ("loop", "SOURCE_REDIRECT_LIMIT"),
    ("redirect_api", "SOURCE_INVALID_URL"), ("timeout", "SOURCE_TIMEOUT"),
])
async def test_bounded_transport_errors(monkeypatch: pytest.MonkeyPatch, mode: str, code: str) -> None:
    """上游异常有可辨别错误码，超大正文和 API 跨域不会进入模型。"""
    def upstream(request: httpx.Request) -> httpx.Response:
        if mode == "timeout":
            raise httpx.ReadTimeout("private upstream detail")
        if mode == "large":
            return httpx.Response(200, content=b"a" * (MAX_SOURCE_BYTES + 1))
        if mode in {"loop", "redirect_api"}:
            return httpx.Response(302, headers={
                "location": "/loop" if mode == "loop" else "https://evil.example.com/",
            })
        return httpx.Response(404 if mode == "missing" else 429)

    original = httpx.AsyncClient
    monkeypatch.setattr(public_http.httpx, "AsyncClient", lambda **kwargs: original(
        **kwargs, transport=httpx.MockTransport(upstream),
    ))
    monkeypatch.setattr(public_http, "public_ip", AsyncMock(return_value="8.8.8.8"))
    with pytest.raises(ApplicationError) as error:
        await fetch_public("https://api.github.com/repos/o/r", github_api=mode == "redirect_api")
    assert error.value.code == code


async def test_successful_https_response_keeps_final_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """读取成功保留真实跳转后的 URL 与响应编码。"""
    def upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(301, headers={"location": "/article"})
        return httpx.Response(200, headers={"content-type": "text/plain; charset=utf-8"}, text="正文")

    original = httpx.AsyncClient
    monkeypatch.setattr(public_http.httpx, "AsyncClient", lambda **kwargs: original(
        **kwargs, transport=httpx.MockTransport(upstream),
    ))
    monkeypatch.setattr(public_http, "public_ip", AsyncMock(return_value="8.8.8.8"))
    result = await fetch_public("https://example.com")
    assert result.url == "https://example.com/article"
    assert result.content_type == "text/plain" and result.content.decode(result.encoding) == "正文"


async def test_article_text_links_and_character_pagination(monkeypatch: pytest.MonkeyPatch) -> None:
    """链接可继续跟进，导航和脚本不混入正文，截断后能继续读取。"""
    html = '<title>实现说明</title><nav>导航</nav><script>secret()</script><style>hidden</style>'
    html += '<article><p>' + "a" * 130 + '</p><a href="/docs">文档</a><a href="javascript:alert(1)">坏链</a></article>'
    monkeypatch.setattr(sources, "fetch_public", AsyncMock(return_value=text_response(html)))
    first = await sources.read_web_page(sources.WebPageArgs(url="https://example.com", max_chars=100))
    assert first["title"] == "实现说明" and first["content"] == "a" * 100
    assert first["truncated"] and first["next_offset"] == 100
    assert first["links"] == ["https://example.com/docs"]
    last = await sources.read_web_page(sources.WebPageArgs(url="https://example.com", offset=100, max_chars=100))
    assert last["truncated"] is False and "secret" not in str(last)


@pytest.mark.parametrize("response,code", [
    (text_response("binary", "image/png"), "SOURCE_UNSUPPORTED_TYPE"),
    (text_response("<script>js()</script>"), "SOURCE_EMPTY_TEXT"),
    (PublicResponse("https://example.com", "text/plain", b"\xff", "utf-8"), "SOURCE_INVALID_TEXT"),
])
async def test_pages_with_no_usable_text_are_explicit_failures(
    monkeypatch: pytest.MonkeyPatch, response: PublicResponse, code: str,
) -> None:
    """无正文和二进制不能作为已读全文返回。"""
    monkeypatch.setattr(sources, "fetch_public", AsyncMock(return_value=response))
    with pytest.raises(ApplicationError) as caught:
        await sources.read_web_page(sources.WebPageArgs(url="https://example.com"))
    assert caught.value.code == code


@pytest.mark.parametrize("overrides", [
    {"repository": "https://github.com/o/r"}, {"repository": "o/.."}, {"path": "../private"},
    {"path": "/root"}, {"path": "a\\b"}, {"ref": "a/../b"}, {"ref": "main\n"}, {"headers": {}},
])
def test_github_arguments_cannot_override_endpoint_or_supply_credentials(overrides: dict[str, object]) -> None:
    """仓库与路径是结构化输入，不接受任意 API URL 或请求头。"""
    with pytest.raises(ValidationError):
        sources.GitHubListArgs.model_validate({"repository": "owner/repo", **overrides})


async def test_directory_ref_is_resolved_once_and_pagination_pins_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    """含斜杠分支被正确编码，目录分页固定到真实 SHA。"""
    entries = [{"path": f"src/file{i}.py", "type": "file", "size": 10} for i in range(3)]
    fetch = AsyncMock(side_effect=[{"sha": SHA}, entries, entries])
    monkeypatch.setattr(sources, "_github_json", fetch)
    first = await sources.github_list_files(sources.GitHubListArgs(
        repository="owner/repo", ref="feature/im", path="src", limit=2,
    ))
    assert first["commit"] == SHA and first["next_offset"] == 2 and first["truncated"]
    assert "commits/feature%2Fim" in fetch.call_args_list[0].args[0]
    assert f"contents/src?ref={SHA}" in fetch.call_args_list[1].args[0]
    last = await sources.github_list_files(sources.GitHubListArgs(
        repository="owner/repo", ref=SHA, path="src", offset=2, limit=2,
    ))
    assert last["entries"] == entries[2:] and last["truncated"] is False and fetch.await_count == 3


async def test_default_branch_and_api_directory_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认分支由上游确定；达到 API 上限不会声称扫描了完整目录。"""
    fetch = AsyncMock(side_effect=[[{"sha": SHA}], [{"path": str(i)} for i in range(1000)]])
    monkeypatch.setattr(sources, "_github_json", fetch)
    result = await sources.github_list_files(sources.GitHubListArgs(repository="owner/repo", offset=900))
    assert result["directory_limit_reached"] and result["truncated"] and result["next_offset"] is None
    assert fetch.call_args_list[0].args[0].endswith("/commits?per_page=1")


def file_data(text: str) -> dict[str, object]:
    """模拟 GitHub 的 Base64 文件协议。"""
    return {"type": "file", "encoding": "base64", "content": base64.b64encode(text.encode()).decode(), "sha": "blob"}


async def test_file_line_pagination_preserves_source_links(monkeypatch: pytest.MonkeyPatch) -> None:
    """源码内容保留缩进，分段引用指向同一 commit 的具体行。"""
    monkeypatch.setattr(sources, "_github_json", AsyncMock(return_value=file_data("def main():\n    pass\n# end")))
    result = await sources.github_read_file(sources.GitHubReadArgs(
        repository="owner/repo", ref=SHA, path="src/a b.py", start_line=2, max_lines=1,
    ))
    assert result["content"] == "2:     pass"
    assert result["url"] == f"https://github.com/owner/repo/blob/{SHA}/src/a%20b.py#L2-L2"
    assert result["next_start_line"] == 3 and result["total_lines"] == 3


@pytest.mark.parametrize("data,code", [
    ([], "SOURCE_NOT_FILE"), ({"type": "dir"}, "SOURCE_NOT_FILE"),
    ({"type": "file", "submodule_git_url": "https://example.com"}, "SOURCE_NOT_FILE"),
    ({"type": "file", "encoding": "none"}, "SOURCE_UNSUPPORTED_FILE"),
    ({"type": "file", "encoding": "base64", "content": "???"}, "SOURCE_UNSUPPORTED_FILE"),
    (file_data("a\x00b"), "SOURCE_UNSUPPORTED_FILE"),
    (file_data("x" * 20001), "SOURCE_LINE_TOO_LONG"),
])
async def test_unreadable_files_are_not_fabricated_as_source(
    monkeypatch: pytest.MonkeyPatch, data: object, code: str,
) -> None:
    """目录、子模块、二进制和超长行都有明确边界。"""
    monkeypatch.setattr(sources, "_github_json", AsyncMock(return_value=data))
    with pytest.raises(ApplicationError) as caught:
        await sources.github_read_file(sources.GitHubReadArgs(repository="o/r", path="x", ref=SHA))
    assert caught.value.code == code


async def test_file_character_budget_returns_continuation(monkeypatch: pytest.MonkeyPatch) -> None:
    """较长代码按完整行截断，下一页不会跳过未读取的行。"""
    monkeypatch.setattr(sources, "_github_json", AsyncMock(return_value=file_data("x" * 11000 + "\nsecond" * 2000)))
    result = await sources.github_read_file(sources.GitHubReadArgs(repository="o/r", path="x", ref=SHA, max_lines=300))
    assert len(str(result["content"])) <= 20000 and result["truncated"] and result["next_start_line"]


def test_tools_are_available_without_personal_keys_and_honor_space_policy() -> None:
    """默认助手可用公开读取，空间停用策略和审计裁剪仍然有效。"""
    from unittest.mock import Mock

    settings = Settings(_env_file=None)
    registry = build_default_registry(settings)
    assembler = AgentAssembler(Mock(), registry, settings)
    assembly = assembler.default_assembly(disabled_tools=frozenset({"github_read_file"}))
    assert {"read_web_page", "github_list_files"} <= assembly.tool_keys
    assert "github_read_file" not in assembly.tool_keys and "web_search" not in assembly.tool_keys
    for spec in sources.source_reading_specs(settings):
        assert spec.risk == "read" and spec.approval == "never" and spec.budget_kind == "read"
        audit = spec.audit(sources.WebPageArgs(url="https://example.com"), {"content": "private source", "commit": SHA})
        assert audit == {"commit": SHA} and "private source" not in json.dumps(audit)
