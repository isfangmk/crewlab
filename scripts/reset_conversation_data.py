"""重置环境：清空对话相关数据，保留设置/助理/技能/MCP/记忆/用户/租户/知识库。

用法（在 backend 目录，用项目 venv）：
    ../.venv/Scripts/python.exe ../scripts/reset_conversation_data.py
    ../.venv/Scripts/python.exe ../scripts/reset_conversation_data.py --yes   # 跳过确认

清理范围（按外键依赖逆序 TRUNCATE ... RESTART IDENTITY CASCADE）：
- 对话/会话/交付物：chat_messages, chat_attachments, artifacts, share_tokens,
  collaboration_members, plan_items, chat_sessions
- 观测/ADK 运行时：observation_tool_calls, observation_turns, events, sessions,
  adk_internal_metadata, user_states, app_states
- 审批/审计/工作流/触发器/发布：approvals, approval_rules, audit_logs,
  sandbox_executions, workflow_node_runs, workflow_runs, workflows,
  trigger_runs, trigger_rules, published_channels

保留：app_settings, llm_providers, secret_credentials, mcp_servers,
mcp_oauth_*, mcp_tool_embeddings, user_agents, user_skills, memory_items,
users, tenants, api_tokens, knowledge_*, vector_items, alembic_version。
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

# 以项目 backend 为根导入 app.db，避免受当前工作目录影响。
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import text  # noqa: E402

from app.db import engine  # noqa: E402

# 按外键依赖逆序：子表在前，父表在后。
TABLES_TO_CLEAR: tuple[str, ...] = (
    # 对话/会话/交付物
    "chat_messages",
    "chat_attachments",
    "artifacts",
    "share_tokens",
    "collaboration_members",
    "plan_items",
    "chat_sessions",
    # 观测/ADK 运行时
    "observation_tool_calls",
    "observation_turns",
    "events",
    "sessions",
    "adk_internal_metadata",
    "user_states",
    "app_states",
    # 审批/审计/工作流/触发器/发布
    "approvals",
    "approval_rules",
    "audit_logs",
    "sandbox_executions",
    "workflow_node_runs",
    "workflow_runs",
    "workflows",
    "trigger_runs",
    "trigger_rules",
    "published_channels",
)


async def reset(skip_confirm: bool) -> None:
    async with engine.connect() as conn:
        # 只清理确实存在的表，避免 schema 未迁移时报错。
        existing: list[str] = []
        for table in TABLES_TO_CLEAR:
            found = await conn.scalar(
                text(
                    "SELECT 1 FROM information_schema.tables "
                    "WHERE table_schema = 'public' AND table_name = :name"
                ),
                {"name": table},
            )
            if found:
                existing.append(table)

        if not skip_confirm:
            print("即将清空以下表（TRUNCATE RESTART IDENTITY CASCADE）：")
            for table in existing:
                print(f"  - {table}")
            print("\n设置/助理/技能/MCP/记忆/用户/租户/知识库数据将保留。")
            answer = input("确认执行？输入 yes 继续：").strip().lower()
            if answer != "yes":
                print("已取消")
                return

        for table in existing:
            # 表名来自白名单常量，非外部输入。
            await conn.execute(text(f"TRUNCATE TABLE {table} RESTART IDENTITY CASCADE"))  # noqa: S608
            print(f"已清空 {table}")
        await conn.commit()

    print(f"\n完成：清空 {len(existing)} 张表")


def main() -> None:
    parser = argparse.ArgumentParser(description="重置对话相关数据")
    parser.add_argument("--yes", action="store_true", help="跳过确认直接执行")
    args = parser.parse_args()
    asyncio.run(reset(args.yes))


if __name__ == "__main__":
    main()
