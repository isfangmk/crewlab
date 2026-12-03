"""清理平台业务数据：只保留助理 / skill / 记忆 / 知识库 / MCP + 平台基础数据。

运行（仓库根目录）：
    backend/.venv/Scripts/python.exe scripts/clean_platform_data.py

不可逆且**不备份**。保留清单写死在下方；清空其余表前会打印行数并要求输入 yes。
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_BACKEND = _REPO_ROOT / "backend"

from dotenv import load_dotenv

load_dotenv(_BACKEND / ".env")
os.chdir(_BACKEND)
sys.path.insert(0, str(_BACKEND))

from sqlalchemy import text

from app.db import SessionLocal

# 保留（不清）：
#   基础: users tenants api_tokens app_settings llm_providers
#   业务: user_agents user_skills memory_items
#         knowledge_docs knowledge_chunks knowledge_sources
#         mcp_servers mcp_tool_embeddings mcp_oauth_states mcp_oauth_tokens
#   vector_items 保留 knowledge_chunks / mcp_tools / memory_items 三类 namespace
TRUNCATE_TABLES = [
    "approval_rules", "approvals", "artifacts", "audit_logs",
    "chat_attachments", "chat_messages", "chat_sessions",
    "collaboration_members", "events", "observation_tool_calls",
    "observation_turns", "plan_items", "published_channels",
    "sandbox_executions", "share_tokens", "trigger_rules", "trigger_runs",
    "workflow_node_runs", "workflow_runs", "workflows",
    # adk_internal_metadata 不在清单里：它存 ADK 会话表的 schema_version，
    # 清空后 prepare_tables() 会判库 malformed 导致服务起不来（基础设施元数据）。
    "app_states", "user_states",
    "secret_credentials",
]

KEEP_VECTOR_SUFFIXES = ("knowledge_chunks", "mcp_tools", "memory_items")


async def main() -> None:
    async with SessionLocal() as db:
        print("=== 将清空的表（行数）===")
        total = 0
        for table in TRUNCATE_TABLES:
            count = (await db.execute(text(f"SELECT count(*) FROM {table}"))).scalar()
            total += count
            print(f"  {count:>8}  {table}")
        vec_drop = (await db.execute(text(
            "SELECT count(*) FROM vector_items WHERE "
            "namespace NOT LIKE '%knowledge_chunks' AND "
            "namespace NOT LIKE '%mcp_tools' AND "
            "namespace NOT LIKE '%memory_items'"
        ))).scalar()
        print(f"  {vec_drop:>8}  vector_items (非保留 namespace)")
        print(f"\n合计将删除 {total + vec_drop} 行；助理/skill/记忆/知识库/MCP/平台配置/向量三类均保留。")

        if input("确认清空？输入 yes 继续：").strip().lower() != "yes":
            print("已取消，未做任何改动。")
            return

        try:
            for table in TRUNCATE_TABLES:
                await db.execute(text(f"TRUNCATE TABLE {table} RESTART IDENTITY CASCADE"))
            await db.execute(text(
                "DELETE FROM vector_items WHERE "
                "namespace NOT LIKE '%knowledge_chunks' AND "
                "namespace NOT LIKE '%mcp_tools' AND "
                "namespace NOT LIKE '%memory_items'"
            ))
            await db.commit()
        except Exception:
            await db.rollback()
            raise

        print("\n=== 清理完成，剩余行数 ===")
        r = await db.execute(text(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename"
        ))
        for (table,) in r.all():
            count = (await db.execute(text(f"SELECT count(*) FROM {table}"))).scalar()
            print(f"  {count:>8}  {table}")


if __name__ == "__main__":
    asyncio.run(main())
