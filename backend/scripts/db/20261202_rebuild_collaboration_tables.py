"""表结构变更：删除旧的 plan_items / collaboration_members 表，按当前模型重建。

旧 plan_items 的 id 为 varchar(32)、result/error NOT NULL，与新模型不兼容，
直接删除重建（用户已确认）。重建后由服务启动的 Base.metadata.create_all 建表；
为在本脚本内立即见效，这里按模型 DDL 建表。重复执行安全。

用法：.venv/Scripts/python.exe scripts/db/20261202_rebuild_collaboration_tables.py
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

import asyncpg  # noqa: E402

DDL = {
    "plan_items": """
        CREATE TABLE plan_items (
            id SERIAL PRIMARY KEY,
            session_id VARCHAR(36) NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
            seq INTEGER NOT NULL,
            item_key VARCHAR(64) NOT NULL,
            title VARCHAR(512) NOT NULL,
            executor VARCHAR(128) NOT NULL,
            status VARCHAR(32) NOT NULL,
            result TEXT,
            error TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            tenant_id INTEGER NOT NULL DEFAULT 1 REFERENCES tenants(id) ON DELETE CASCADE
        )
    """,
    "collaboration_members": """
        CREATE TABLE collaboration_members (
            id SERIAL PRIMARY KEY,
            parent_session_id VARCHAR(36) NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
            member_session_id VARCHAR(36) REFERENCES chat_sessions(id) ON DELETE CASCADE,
            role VARCHAR(128) NOT NULL,
            task TEXT NOT NULL,
            status VARCHAR(32) NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            tenant_id INTEGER NOT NULL DEFAULT 1 REFERENCES tenants(id) ON DELETE CASCADE
        )
    """,
}

INDEXES = [
    "CREATE INDEX ix_plan_items_session_seq ON plan_items(session_id, seq)",
    "CREATE INDEX ix_plan_items_session_key ON plan_items(session_id, item_key)",
    "CREATE INDEX ix_collab_members_parent ON collaboration_members(parent_session_id, created_at)",
]


async def main() -> None:
    url = os.environ["DATABASE_URL"]
    if not url.startswith("postgresql"):
        raise SystemExit(f"本脚本仅支持 PostgreSQL，当前: {url.split('://')[0]}")
    dsn = url.replace("postgresql+asyncpg://", "postgresql://", 1)
    conn = await asyncpg.connect(dsn)
    try:
        for table, ddl in DDL.items():
            await conn.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
            await conn.execute(ddl)
            print(f"已重建表: {table}")
        for index in INDEXES:
            await conn.execute(index)
        print("索引已创建")
    finally:
        await conn.close()
    print("完成")


asyncio.run(main())
