"""子代理生命周期管理工具：主 LLM 查状态、取结论、中途停止。

与 delegate_task 配套：派发后立即返回、子任务后台跑，主助理用这三个工具
按需管理。数据权威源是 CollaborationMember（DB），停止复用 chat_service.stop_session。
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from app.db import SessionLocal
from app.models.collaboration import CollaborationMember

logger = logging.getLogger(__name__)


def _session_id(tool_context: Any) -> str:
    session = getattr(tool_context, "session", None) if tool_context is not None else None
    return str(getattr(session, "id", "") or "")


def _elapsed_seconds(row: CollaborationMember) -> int:
    if row.created_at is None:
        return 0
    end = row.updated_at if row.status not in ("running",) else datetime.now(timezone.utc)
    try:
        return max(0, int((end - row.created_at).total_seconds()))
    except (TypeError, ValueError):
        return 0


async def get_subagent_status(tool_context: Any = None) -> dict:
    """查询当前会话所有子代理的状态、耗时与停止原因（权威读 DB）。"""
    parent_session_id = _session_id(tool_context)
    if not parent_session_id:
        raise ValueError("get_subagent_status 需要会话上下文")
    async with SessionLocal() as db:
        rows = (
            await db.execute(
                select(CollaborationMember)
                .where(CollaborationMember.parent_session_id == parent_session_id)
                .order_by(CollaborationMember.created_at, CollaborationMember.id)
            )
        ).scalars().all()
        members = [
            {
                "role": row.role,
                "session_id": row.member_session_id or "",
                "task": row.task,
                "status": row.status,
                "stop_reason": row.stop_reason or "",
                "elapsed_seconds": _elapsed_seconds(row),
                "dispatch_id": row.dispatch_id,
            }
            for row in rows
        ]
    return {
        "status": "ok",
        "total": len(members),
        "running": sum(1 for m in members if m["status"] == "running"),
        "members": members,
    }


async def get_subagent_result(
    role: str = "", session_id: str = "", tool_context: Any = None
) -> dict:
    """取某个子代理的最终结论；role 或 session_id 指定，缺省取最近一条。

    失败/停止时返回 error 与已落库的部分 result（边跑边落，不丢中途结论）。
    """
    parent_session_id = _session_id(tool_context)
    if not parent_session_id:
        raise ValueError("get_subagent_result 需要会话上下文")
    if not role and not session_id:
        raise ValueError("get_subagent_result 需要 role 或 session_id")
    async with SessionLocal() as db:
        rows = (
            await db.execute(
                select(CollaborationMember)
                .where(CollaborationMember.parent_session_id == parent_session_id)
                .order_by(CollaborationMember.created_at, CollaborationMember.id)
            )
        ).scalars().all()
    matches = [
        row
        for row in rows
        if (role and row.role == role) or (session_id and row.member_session_id == session_id)
    ]
    if not matches:
        return {"status": "not_found", "role": role, "session_id": session_id}
    row = matches[-1]
    return {
        "status": "ok",
        "role": row.role,
        "session_id": row.member_session_id or "",
        "member_status": row.status,
        "stop_reason": row.stop_reason or "",
        "result": row.result or "",
        "error": row.error or "",
    }


async def stop_subagent(
    role: str = "", session_id: str = "", all: bool = False, tool_context: Any = None
) -> dict:
    """停止运行中的子代理：按 role / session_id 指定，all=True 停全部。

    复用 chat_service.stop_session（按 session_id 停对应子会话），成功后把
    CollaborationMember 标记为 stopped / stop_reason=model。已终态的不重复停。
    """
    parent_session_id = _session_id(tool_context)
    if not parent_session_id:
        raise ValueError("stop_subagent 需要会话上下文")
    if not all and not role and not session_id:
        raise ValueError("stop_subagent 需要 role 或 session_id，或 all=true")

    from app.services.chat import chat_service

    async with SessionLocal() as db:
        rows = (
            await db.execute(
                select(CollaborationMember)
                .where(CollaborationMember.parent_session_id == parent_session_id)
                .order_by(CollaborationMember.created_at, CollaborationMember.id)
            )
        ).scalars().all()
    targets = [
        row
        for row in rows
        if row.status == "running"
        and (
            all
            or (role and row.role == role)
            or (session_id and row.member_session_id == session_id)
        )
    ]
    if not targets:
        return {"status": "ok", "stopped": [], "message": "没有匹配的运行中子代理"}

    stopped: list[dict[str, str]] = []
    for row in targets:
        child_sid = row.member_session_id
        if not child_sid:
            # 子会话还没创建：直接把成员标记 stopped，没有回合可停。
            async with SessionLocal() as db:
                fresh = await db.get(CollaborationMember, row.id)
                if fresh is not None:
                    fresh.status = "stopped"
                    fresh.stop_reason = "model"
                    await db.commit()
            stopped.append({"role": row.role, "session_id": "", "result": "pending"})
            continue
        outcome = await chat_service.stop_session(child_sid)
        async with SessionLocal() as db:
            fresh = await db.get(CollaborationMember, row.id)
            if fresh is not None:
                fresh.status = "stopped"
                fresh.stop_reason = "model"
                await db.commit()
        stopped.append(
            {"role": row.role, "session_id": child_sid, "result": "stopped" if outcome.get("stopped") else "no_active_turn"}
        )
        logger.info("子代理已被主助理停止 parent=%s role=%s child=%s", parent_session_id, row.role, child_sid)

    return {"status": "ok", "stopped": stopped}
