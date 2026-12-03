"""表结构变更：collaboration_members 增加待执行补充指令列。

- pending_instruction：主助理/用户在子代理运行中追加的要求，由成员协程自己取用
  （不走子会话队列，避免停止语义被 orchestrator 的 drain 打破）。

重复执行安全（先查 information_schema 再 ADD COLUMN）。

用法：.venv/Scripts/python.exe scripts/db/20261203_collab_pending_instruction.py
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

import asyncpg  # noqa: E402

COLUMNS = {
    "pending_instruction": "TEXT",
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
    finally:
        await conn.close()
    print("完成")


asyncio.run(main())
