"""使用当前应用配置核对 ONLYOFFICE 命令入口和 JWT。"""

import asyncio
import re
import secrets
from dataclasses import replace

import httpx

from app.core.config import Settings
from app.core.errors import ApplicationError
from app.services.knowledge_office import OFFICE_TIMEOUT_SECONDS, KnowledgeOffice

INVALID_OFFICE_TOKEN = 6
VERSION_PATTERN = re.compile(r"[0-9]+(?:\.[0-9]+){1,3}")


async def request_version(client: httpx.AsyncClient, office: KnowledgeOffice) -> httpx.Response:
    """使用与编辑服务相同的请求签名读取版本号。"""
    command = {"c": "version"}
    token = office.sign({"payload": command, "operation": "command"}, short_lived=True)
    return await client.post(
        f"{office.internal_url}/command", json=command, headers={"Authorization": f"Bearer {token}"},
    )


async def check_editor(client: httpx.AsyncClient, office: KnowledgeOffice) -> str:
    """确认共享密钥可用，同时确认错误签名会被拒绝。"""
    signed = await request_version(client, office)
    if signed.status_code in {401, 403}:
        raise ApplicationError("KNOWLEDGE_EDITOR_SIGNATURE", "编辑器拒绝了平台的 JWT，请核对两边的密钥和代理请求头。")
    signed.raise_for_status()
    result = signed.json()
    if isinstance(result, dict) and result.get("error") == INVALID_OFFICE_TOKEN:
        raise ApplicationError("KNOWLEDGE_EDITOR_SIGNATURE", "编辑器拒绝了平台的 JWT，请核对两边的密钥和代理请求头。")
    version = result.get("version") if isinstance(result, dict) and result.get("error") == 0 else None
    if not isinstance(version, str) or not VERSION_PATTERN.fullmatch(version):
        raise ApplicationError("KNOWLEDGE_EDITOR_VERSION", "编辑器未返回有效版本，请检查内网地址和命令路由。")

    # 同一条只读命令换一把临时密钥，避免把关闭 JWT 的服务误判为配置正确。
    invalid = await request_version(client, replace(office, secret=secrets.token_bytes(32)))
    if invalid.status_code in {401, 403}:
        return version
    invalid.raise_for_status()
    refusal = invalid.json()
    if not isinstance(refusal, dict) or refusal.get("error") != INVALID_OFFICE_TOKEN:
        raise ApplicationError("KNOWLEDGE_EDITOR_JWT_REQUIRED", "未能确认编辑器拒绝错误签名，请核对 JWT 验证配置。")
    return version


async def main() -> int:
    """在应用容器内执行，输出版本或可公开的排查提示。"""
    try:
        office = KnowledgeOffice.configured(Settings())
    except (OSError, ValueError):
        office = None
    if office is None:
        print("在线编辑配置不可用，请核对三个访问地址和密钥文件。")
        return 1

    try:
        async with httpx.AsyncClient(timeout=OFFICE_TIMEOUT_SECONDS, trust_env=False) as client:
            version = await check_editor(client, office)
    except ApplicationError as exc:
        print(exc.message)
        return 1
    except httpx.HTTPError:
        print("无法调用编辑器的内网命令接口，请核对 DNS、HTTPS 证书和代理路由。")
        return 1
    except ValueError:
        print("编辑器命令接口未返回有效 JSON，请核对代理的转发地址。")
        return 1
    print(f"ONLYOFFICE {version}。应用到编辑器的内网连接和 JWT 验证通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
