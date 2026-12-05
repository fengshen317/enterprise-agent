"""使用独立 PostgreSQL 验证设备与云会话的用户边界。"""

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import delete, select

from app.core.config import Settings
from app.main import create_app
from app.models.browser import BrowserRecord
from app.models.identity import Workspace
from app.services.browser_read import BrowserReadService
from tests.auth_helpers import add_identity, cleanup_identities

pytestmark = pytest.mark.integration
BACKEND_DIR = Path(__file__).resolve().parents[1]
PILOT_URL = "https://pilot.example/schedules"


async def test_browser_read_isolates_paired_devices_and_cloud_accounts(monkeypatch: pytest.MonkeyPatch) -> None:
    """同一个工作空间内，设备和云端浏览器结果仍只属于授权用户。"""
    source = Settings()
    if not source.test_database_name:
        pytest.skip("未配置独立 PostgreSQL 测试库")
    name = source.test_sqlalchemy_url.database
    assert name and name.endswith("_test")
    await asyncio.to_thread(
        subprocess.run, [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND_DIR, env={**os.environ, "EA_DATABASE_NAME": name}, check=True,
    )
    settings = source.model_copy(update={
        "database_name": name,
        "environment": "test",
        "knowledge_enabled": False,
        "task_scheduler_enabled": False,
        "schedule_enabled": False,
        "browser_allowed_origin": "",
        "public_app_base_url": "https://pilot.example",
        "browser_runner_url": "http://runner.invalid",
        "browser_runner_token": SecretStr("only-for-this-test"),
        "browser_state_key": SecretStr(Fernet.generate_key().decode()),
    })
    restored: list[object] = []

    async def worker(
        service: BrowserReadService, method: str, path: str, *, body: dict[str, Any] | None = None
    ) -> httpx.Response:
        """用稳定回执替代浏览器，单独核对序列的访问控制。"""
        if path == "/sessions":
            assert body is not None
            restored.append(body["storage_state"])
        if path.endswith("/read"):
            return httpx.Response(200, json={
                "url": PILOT_URL, "title": "定时任务", "columns": ["名称"], "rows": [["测试任务"]], "account": "a",
            })
        if path.endswith("/state"):
            return httpx.Response(200, json={"storage_state": {"cookies": [{"value": "pilot-private"}]}})
        if path.endswith("/frame"):
            return httpx.Response(200, content=b"frame", headers={
                "Content-Type": "image/jpeg", "X-Sequence-Browser-Login": "waiting",
            })
        return httpx.Response(200, json={"title": "定时任务"})

    monkeypatch.setattr(BrowserReadService, "_runner", worker)
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://test") as a,
            httpx.AsyncClient(transport=transport, base_url="http://test") as b,
            httpx.AsyncClient(transport=transport, base_url="http://test") as extension,
        ):
            scope = await add_identity(app, a)
            try:
                async with app.state.database.session_factory() as db:
                    slug = await db.scalar(select(Workspace.slug).where(Workspace.id == scope.workspace_id))
                assert slug
                await add_identity(app, b, workspace=slug)
                assert (await a.get("/api/browser")).json() == {"local_enabled": True, "cloud_enabled": True}
                pairing = await a.post("/api/browser/pairing")
                assert pairing.status_code == 200
                request = {"code": pairing.json()["code"], "name": "本机 Chromium"}
                claims = await asyncio.gather(
                    *(extension.post("/api/browser/pairing/claim", json=request) for _ in range(2))
                )
                assert sorted(response.status_code for response in claims) == [200, 401]
                token = next(response.json()["token"] for response in claims if response.status_code == 200)
                forbidden = await extension.post(
                    "/api/browser/local/snapshot", headers={"Authorization": f"Bearer {token}"},
                    json={
                        "url": "https://unrelated.example/orders", "title": "其他站点", "columns": ["名称"], "rows": [],
                    },
                )
                assert forbidden.status_code == 403 and forbidden.json()["error"]["code"] == "BROWSER_ORIGIN_FORBIDDEN"
                receipt = await extension.post(
                    "/api/browser/local/snapshot", headers={"Authorization": f"Bearer {token}"},
                    json={
                        "url": PILOT_URL + "?private=source", "title": "定时任务", "columns": ["名称"], "rows": [["A"]],
                    },
                )
                assert receipt.status_code == 200
                assert receipt.json()["url"] == PILOT_URL
                assert (await a.get("/api/browser/local")).json()[0]["rows"] == [["A"]]
                assert (await b.get("/api/browser/local")).json() == []

                opts = {"url": PILOT_URL, "columns": ["名称"], "account": "a", "reuse": True}
                started = await a.post("/api/browser/cloud", json=opts)
                assert started.status_code == 200
                path = f"/api/browser/cloud/{started.json()['id']}"
                frame = await a.get(f"{path}/frame")
                assert frame.status_code == 200 and frame.content == b"frame"
                assert frame.headers["x-sequence-browser-login"] == "waiting"
                assert frame.headers["cache-control"] == "no-store"
                assert (await b.get(f"{path}/frame")).status_code == 404
                assert (await b.post(f"{path}/read")).status_code == 404
                read = await a.post(f"{path}/read")
                assert read.status_code == 200 and read.json()["rows"] == [["测试任务"]]
                assert (await a.post(f"{path}/read")).json()["id"] == read.json()["id"]
                async with app.state.database.session_factory() as db:
                    encrypted = await db.scalar(select(BrowserRecord).where(
                        BrowserRecord.user_id == scope.user_id, BrowserRecord.kind == "login",
                    ))
                    assert encrypted is not None and "pilot-private" not in str(encrypted.payload)
                assert (await a.delete(path)).status_code == 204
                assert (await a.post("/api/browser/cloud", json=opts)).status_code == 200
                assert restored[-1] == {"cookies": [{"value": "pilot-private"}]}
                assert (await a.delete("/api/browser/cloud/logins", params={"account": "a"})).status_code == 204
                assert (await a.post("/api/browser/cloud", json=opts)).status_code == 200
                assert restored[-1] is None
            finally:
                async with app.state.database.session_factory.begin() as db:
                    await db.execute(delete(BrowserRecord).where(BrowserRecord.workspace_id == scope.workspace_id))
                await cleanup_identities(app)
