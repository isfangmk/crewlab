"""子代理生命周期管理工具：主 LLM 查状态、取结论、中途停止、补充指令。

与 delegate_task 配套：派发后立即返回、子任务后台跑，主助理用这几个工具
按需管理。数据权威源是 CollaborationMember（DB），停止复用 chat_service.stop_session。

补充指令走子会话自己的队列（turn_input_queue）并标记插话：打断子代理当前回合，
由 orchestrator 起新回合执行——ADK 非 Live 模式不支持运行中注入用户消息，
回合边界是唯一可靠的送达时机。
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update

from app.db import SessionLocal
from app.models.chat import ChatSession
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
            # 条件更新：窗口内成员可能已完成，不能把 done 覆盖成 stopped。
            # 成员协程在起回合前会重新读状态，发现 stopped 即跳过，不再烧 token。
            async with SessionLocal() as db:
                marked = await db.execute(
                    update(CollaborationMember)
                    .where(CollaborationMember.id == row.id)
                    .where(CollaborationMember.status == "running")
                    .values(status="stopped", stop_reason="model", pending_instruction=None)
                )
                await db.commit()
                changed = marked.rowcount or 0
            if not changed:
                continue  # 已完成，交给完成方的状态
            stopped.append({"role": row.role, "session_id": "", "result": "pending"})
            logger.info(
                "待创建子代理已标记停止 parent=%s role=%s member=%s",
                parent_session_id,
                row.role,
                row.id,
            )
            continue
        outcome = await chat_service.stop_session(child_sid)
        async with SessionLocal() as db:
            # 条件更新同理：只停真正还在 running 的成员。
            marked = await db.execute(
                update(CollaborationMember)
                .where(CollaborationMember.id == row.id)
                .where(CollaborationMember.status == "running")
                .values(status="stopped", stop_reason="model", pending_instruction=None)
            )
            await db.commit()
            changed = marked.rowcount or 0
        if not changed:
            continue
        stopped.append(
            {"role": row.role, "session_id": child_sid, "result": "stopped" if outcome.get("stopped") else "no_active_turn"}
        )
        logger.info("子代理已被主助理停止 parent=%s role=%s child=%s", parent_session_id, row.role, child_sid)

    return {"status": "ok", "stopped": stopped}


async def send_subagent_instruction(
    instruction: str,
    role: str = "",
    session_id: str = "",
    tool_context: Any = None,
) -> dict:
    """给正在跑的子代理补充指令：打断当前回合，带着已有上下文接着做。

    instruction 是补充要求（不是重述原任务）；role 或 session_id 指定子代理。
    指令挂在成员行上，由成员协程在当前回合结束后取用并起新回合执行——新回合
    沿用子代理原有的对话上下文，模型接着已有进度往下做。

    ADK 非 Live 模式不支持运行中注入用户消息，所以补充指令在回合边界送达：
    当前回合跑到工具调用边界停下，模型带着补充要求继续。
    """

    parent_session_id = _session_id(tool_context)
    if not parent_session_id:
        raise ValueError("send_subagent_instruction 需要会话上下文")
    text = instruction.strip()
    if not text:
        raise ValueError("instruction 不能为空")
    if not role and not session_id:
        raise ValueError("send_subagent_instruction 需要 role 或 session_id")

    from app.services.chat import chat_stream_orchestrator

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
    if row.status != "running":
        return {
            "status": "not_running",
            "role": row.role,
            "member_status": row.status,
            "message": "该子代理已结束，无法补充指令",
        }

    child_session_id = row.member_session_id or ""
    async with SessionLocal() as db:
        # 条件更新：只有仍是 running 才写入指令。成员收口时用同样的条件判断，
        # 两边都不会丢指令（谁先提交，另一方都看得见对方的结果）。
        # 追加走行锁：并发投递时后一条能看到前一条的内容，不会互相覆盖。
        locked = (
            await db.execute(
                select(CollaborationMember)
                .where(CollaborationMember.id == row.id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if locked is None or locked.status != "running":
            await db.rollback()
            return {
                "status": "not_running",
                "role": row.role,
                "member_status": locked.status if locked is not None else "unknown",
                "message": "该子代理已结束，无法补充指令",
            }
        locked.pending_instruction = (
            f"{locked.pending_instruction}\n{text}" if locked.pending_instruction else text
        )
        await db.commit()
    # 打断子代理当前回合：置位 abort_event，ADK 官方中断通道立即唤醒在途调用。
    # 打断后当前回合收口，成员协程取走 pending_instruction 起新回合。
    # 子会话还没建（刚派发）时无从打断，指令照样入库，成员协程取得到。
    interrupted = False
    if child_session_id:
        interrupted = await chat_stream_orchestrator.request_interrupt(child_session_id)
    logger.info(
        "补充指令已投递给子代理 parent=%s role=%s child=%s interrupted=%s",
        parent_session_id,
        row.role,
        child_session_id,
        interrupted,
    )
    return {
        "status": "sent",
        "role": row.role,
        "session_id": child_session_id,
        "instruction": text,
        "interrupted": interrupted,
        "message": "补充指令已送达，子代理将带着已有上下文继续执行",
    }

