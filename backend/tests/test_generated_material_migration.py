"""在独立 PostgreSQL schema 验证历史材料来源分类及无损回退。"""

import importlib.util
import json
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import Settings
from app.models.base import Base

pytestmark = pytest.mark.integration
MIGRATION_PATH = Path(__file__).resolve().parents[1] / "alembic/versions/0032_generated_materials.py"


async def test_material_migration_preserves_bytes_and_classifies_only_verified_generation() -> None:
    """同内容上传不误分类，其他用户引用和无来源文件不能冒充生成文件。"""
    settings = Settings()
    if not settings.test_database_name:
        pytest.skip("未配置独立测试库")
    engine = create_async_engine(settings.test_sqlalchemy_url)
    schema = "material_probe_" + uuid4().hex
    spec = importlib.util.spec_from_file_location("generated_material_migration", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    workspace, owner = uuid4(), uuid4()
    source, other = uuid4(), uuid4()
    uploaded, generated, unknown, wrong_owner = [uuid4() for _ in range(4)]

    def migrate(connection: Connection, direction: str) -> None:
        """沿用应用约束命名，在限定 schema 运行真实迁移。"""
        context = MigrationContext.configure(connection, opts={"target_metadata": Base.metadata})
        with Operations.context(context):
            getattr(migration, direction)()

    try:
        async with engine.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            await connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            await connection.execute(text("CREATE TABLE system_metadata (key text PRIMARY KEY, value text NOT NULL)"))
            await connection.execute(text("INSERT INTO system_metadata VALUES ('schema_version', '31')"))
            await connection.execute(text(
                "CREATE TABLE conversations (id uuid PRIMARY KEY, workspace_id uuid, created_by_user_id uuid)"
            ))
            await connection.execute(text(
                "CREATE TABLE messages (conversation_id uuid, role text, attachments jsonb)"
            ))
            await connection.execute(text(
                "CREATE TABLE chat_attachments (id uuid PRIMARY KEY, workspace_id uuid, owner_user_id uuid, data bytea)"
            ))
            await connection.execute(text("INSERT INTO conversations VALUES (:id, :workspace, :owner)"), [
                {"id": source, "workspace": workspace, "owner": owner},
                {"id": other, "workspace": workspace, "owner": uuid4()},
            ])
            await connection.execute(text("INSERT INTO chat_attachments VALUES (:id, :workspace, :owner, :data)"), [
                {"id": identifier, "workspace": workspace, "owner": owner, "data": b"same-original-bytes"}
                for identifier in (uploaded, generated, unknown, wrong_owner)
            ])
            await connection.execute(text("INSERT INTO messages VALUES (:source, :role, CAST(:refs AS jsonb))"), [
                {"source": source, "role": "user", "refs": json.dumps([{"id": str(uploaded)}])},
                {"source": source, "role": "assistant", "refs": json.dumps([{"id": str(generated)}])},
                {"source": other, "role": "assistant", "refs": json.dumps([{"id": str(wrong_owner)}])},
            ])
            await connection.run_sync(migrate, "upgrade")
            rows = dict((await connection.execute(text("SELECT id, origin FROM chat_attachments"))).all())
            assert rows == {uploaded: "uploaded", generated: "generated", unknown: "uploaded", wrong_owner: "uploaded"}
            assert await connection.scalar(text("SELECT value FROM system_metadata")) == "32"
            await connection.run_sync(migrate, "downgrade")
            assert await connection.scalar(text("SELECT value FROM system_metadata")) == "31"
            assert (await connection.execute(text("SELECT data FROM chat_attachments"))).scalars().all() == [
                b"same-original-bytes",
            ] * 4
            await connection.run_sync(migrate, "upgrade")
            assert await connection.scalar(text("SELECT count(*) FROM chat_attachments WHERE origin='generated'")) == 1
    finally:
        async with engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await engine.dispose()
