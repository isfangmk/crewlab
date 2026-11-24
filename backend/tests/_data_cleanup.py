"""测试数据自动清理：按主键差集删除每个测试新增的行。

没有统一的测试标记，因此用通用做法——测试前快照各表主键，测试后删除新增主键。
只删本次测试新增的行，不动测试前已存在的任何数据（含 seed 与真实用户数据）。
所有删除按外键依赖逆序，在同一事务内完成。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# 删除顺序：子表先于父表。未列出的表按主键快照顺序追加在后面。
# 这里列出的是有外键依赖的核心表；其余表无外键或依赖这些表。
_DELETE_ORDER = [
    "observation_tool_calls",
    "observation_turns",
    "approval_rules",
    "approvals",
    "artifacts",
    "chat_attachments",
    "chat_messages",
    "share_tokens",
    "eval_share_tokens",
    "eval_annotations",
    "eval_case_results",
    "eval_judge_scores",
    "eval_cases",
    "eval_runs",
    "eval_datasets",
    "eval_judge_configs",
    "task_graph_nodes",
    "task_graph_runs",
    "workflow_node_runs",
    "workflow_runs",
    "workflow_versions",
    "workflows",
    "trigger_runs",
    "trigger_rules",
    "mcp_oauth_tokens",
    "mcp_oauth_states",
    "mcp_servers",
    "mcp_tool_embeddings",
    "knowledge_chunks",
    "knowledge_docs",
    "knowledge_sources",
    "memory_items",
    "vector_items",
    "user_agent_versions",
    "user_agents",
    "user_skill_versions",
    "user_skills",
    "secret_credentials",
    "published_channels",
    "chat_sessions",
    "users",
    "audit_logs",
    "sandbox_executions",
    "events",
    "user_states",
    "app_states",
    "api_tokens",
    "app_settings",
    "llm_providers",
]

# 这些表是系统运行必需的 seed；测试若新增行也清理，但基线行绝不删除。
# 差集语义已保证只删新增，这里保留清单仅作说明，不参与过滤。


def _pk_sql(table: str, columns: list[str]) -> str:
    """构造主键选择表达式，兼容复合主键。"""

    if len(columns) == 1:
        # 表名/列名来自 information_schema，非外部输入
        return f"SELECT {columns[0]}::text FROM {table}"  # noqa: S608
    # PG 标准字符串不解释 \x 转义，必须用 E'' 扩展串才能产出真 0x1F 分隔符，
    # 否则与下方 Python 的 "\x1f" split 不一致，复合主键切不开导致缺 bind 参数、
    # 清理中途抛错整批回滚（典型受害者：ADK sessions 的复合主键）。
    # NULL 列用哨兵占位，保证段数与列数一致；_pk_where 同步用 coalesce 匹配。
    _NULL_SENTINEL = "_PK_NULL_"
    parts = ", ".join(f"coalesce({c}::text, '{_NULL_SENTINEL}')" for c in columns)
    return f"SELECT concat_ws(E'\\x1f', {parts}) FROM {table}"  # noqa: S608


def _pk_where(table: str, columns: list[str]) -> str:
    """构造按主键删除的 WHERE 条件，参数名 pk0/pk1...。"""

    _NULL_SENTINEL = "_PK_NULL_"
    parts = " AND ".join(
        f"coalesce({c}::text, '{_NULL_SENTINEL}') = :pk{i}" for i, c in enumerate(columns)
    )
    return f"DELETE FROM {table} WHERE {parts}"  # noqa: S608


async def _primary_keys(db: AsyncSession) -> dict[str, list[str]]:
    """读取各表主键列，按 _DELETE_ORDER 排序。"""

    rows = (
        await db.execute(
            text(
                """
                SELECT tc.table_name, kcu.column_name
                FROM information_schema.table_constraints tc
                JOIN information_schema.key_column_usage kcu
                  ON tc.constraint_name = kcu.constraint_name
                 AND tc.table_schema = kcu.table_schema
                WHERE tc.constraint_type = 'PRIMARY KEY'
                  AND tc.table_schema = current_schema()
                ORDER BY tc.table_name, kcu.ordinal_position
                """
            )
        )
    ).all()
    pks: dict[str, list[str]] = {}
    for table, column in rows:
        pks.setdefault(table, []).append(column)
    return pks


async def snapshot(db: AsyncSession) -> dict[str, set[str]]:
    """快照各表现有主键集合。"""

    pks = await _primary_keys(db)
    out: dict[str, set[str]] = {}
    for table, columns in pks.items():
        out[table] = set((await db.execute(text(_pk_sql(table, columns)))).scalars().all())
    return out


async def cleanup_new_rows(db: AsyncSession, before: dict[str, set[str]]) -> int:
    """删除快照之后新增的行，返回删除行数。只删新增，基线行不动。"""

    pks = await _primary_keys(db)
    ordered = [t for t in _DELETE_ORDER if t in pks] + [t for t in pks if t not in _DELETE_ORDER]
    deleted = 0
    for table in ordered:
        columns = pks[table]
        current = set((await db.execute(text(_pk_sql(table, columns)))).scalars().all())
        added = current - before.get(table, set())
        if not added:
            continue
        stmt = text(_pk_where(table, columns))
        for key in added:
            values = key.split("\x1f")
            params: dict[str, Any] = {f"pk{i}": v for i, v in enumerate(values)}
            await db.execute(stmt, params)
            deleted += 1
    await db.commit()
    return deleted
