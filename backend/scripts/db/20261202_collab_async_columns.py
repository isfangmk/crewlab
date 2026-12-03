"""表结构变更：collaboration_members 增加异步编排字段。

- dispatch_id：一次派发批次 id（历史行回填为空串，兼容）
- result / error / stop_reason：边跑边落的结论、失败原因、停止原因
- status 扩展为 running|done|failed|stopped|superseded（仅加注释约束，历史行不动）
- 新增 dispatch 维度索引

重复执行安全（先查 information_schema 再 ADD COLUMN）。

用法：.venv/Scripts/python.exe scripts/db/20261202_collab_async_columns.py
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

import asyncpg  # noqa: E402

# (列名, 列定义)；历史行用默认值兼容
COLUMNS = {
    "dispatch_id": "VARCHAR(36) NOT NULL DEFAULT ''",
    "result": "TEXT",
    "error": "TEXT",
    "stop_reason": "VARCHAR(32)",
}


async def main() -> None:
    url = os.environ["DATABASE_URL"]
    if not url.startswith("postgresql"):
        raise SystemExit(f"本脚本仅支持 PostgreSQL，当前: {url.split('://')[0]}")
    dsn = url.replace("postgresql+asyncpg://", "postgresql://", 1)
    conn = await asyncpg.connect(dsn)
    try:
        existing = await conn.fetch(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name='collaboration_members'"
        )
        names = {row["column_name"] for row in existing}
        for name, definition in COLUMNS.items():
            if name in names:
                print(f"列已存在，跳过: {name}")
                continue
            await conn.execute(
                f"ALTER TABLE collaboration_members ADD COLUMN {name} {definition}"
            )
            print(f"已加列: {name}")
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_collab_members_dispatch "
            "ON collaboration_members(dispatch_id, status)"
        )
        print("索引已就绪")
    finally:
        await conn.close()
    print("完成")


asyncio.run(main())
