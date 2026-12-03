"""表结构变更：删除评测（eval）功能的 8 张表。

评测功能已整体下线（后端 API/服务/模型、前端页面与路由全部移除），
这 8 张表不再被任何代码读写，随之下线。

外键关系（全在 eval 域内部，无外部表指向它们）：
  eval_datasets → eval_cases / eval_runs / eval_judge_configs
  eval_runs     → eval_case_results / eval_share_tokens
  eval_case_results → eval_judge_scores / eval_annotations

重复执行安全（IF EXISTS）。

用法：.venv/Scripts/python.exe scripts/db/20261203_drop_eval_tables.py
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

import asyncpg  # noqa: E402

# 叶子表先删（有子表的先删子表，避免外键约束报错）
TABLES = (
    "eval_annotations",
    "eval_judge_scores",
    "eval_case_results",
    "eval_share_tokens",
    "eval_judge_configs",
    "eval_cases",
    "eval_runs",
    "eval_datasets",
)


async def main() -> None:
    url = os.environ["DATABASE_URL"]
    if not url.startswith("postgresql"):
        raise SystemExit(f"本脚本仅支持 PostgreSQL，当前: {url.split('://')[0]}")
    dsn = url.replace("postgresql+asyncpg://", "postgresql://", 1)
    conn = await asyncpg.connect(dsn)
    try:
        for table in TABLES:
            await conn.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
            print(f"已删除表: {table}")
    finally:
        await conn.close()
    print("完成")


asyncio.run(main())
