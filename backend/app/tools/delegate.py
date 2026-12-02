"""多智能体协作工具：把任务拆给多路子代理，各自在独立会话里流式跑完。

子代理是真正的 chat session：用 begin_streamed_turn 起后台回合，帧自动进该会话
的 turn stream 并落库，前端右侧面板与跨页面恢复直接复用现有链路。
一期只做「一次性跑完取结论」，不做运行中追加指令（supplement）与挂起答复（esc）。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from sqlalchemy import select

from app.db import SessionLocal
from app.models.chat import ChatSession
from app.models.collaboration import CollaborationMember

logger = logging.getLogger(__name__)

_VALID_MODES = frozenset({"parallel", "serial"})

# 统筹类内置工具：只属于主助理（拆解、派发、记录推进）。
# 子代理拿到它们就会自我定位成统筹者，衍生递归委派与任务列表互相覆盖。
_COORDINATION_TOOLS = frozenset(
    {"delegate_task", "update_plan", "mark_plan_item", "clear_plan"}
)


async def _member_builtin_tools(agent_id: str | None) -> list[str] | None:
    """子代理的内置工具名单：继承父助理，剔除统筹类工具。

    返回 None 表示不覆盖（沿用父助理名单）；父助理没配内置工具时同样是 None。
    """

    if not agent_id:
        return None
    from app.services.agent import agent_service

    async with SessionLocal() as db:
        try:
            agent = await agent_service.get_agent(db, agent_id)
        except LookupError:
            return None
    return [name for name in agent.builtin_tools if name not in _COORDINATION_TOOLS]



def _session_id(tool_context: Any) -> str:
    session = getattr(tool_context, "session", None) if tool_context is not None else None
    return str(getattr(session, "id", "") or "")


def _parse_members(members_json: str) -> list[dict[str, str]]:
    try:
        raw = json.loads(members_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"members_json 不是合法 JSON: {exc}") from exc
    if not isinstance(raw, list) or len(raw) == 0:
        raise ValueError("members_json 必须是非空数组")
    members: list[dict[str, str]] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise ValueError(f"第 {index + 1} 项不是对象")
        role = str(entry.get("role", "")).strip()
        instruction = str(entry.get("instruction", "")).strip()
        if not role or not instruction:
            raise ValueError(f"第 {index + 1} 项缺少 role 或 instruction")
        if role in seen:
            raise ValueError(f"角色名重复: {role}")
        seen.add(role)
        mode = str(entry.get("mode", "parallel") or "parallel").strip()
        if mode not in _VALID_MODES:
            raise ValueError(f"第 {index + 1} 项 mode 必须是 parallel/serial")
        members.append(
            {
                "role": role,
                "instruction": instruction,
                "mode": mode,
                "task": str(entry.get("task", "") or "").strip(),
            }
        )
    return members


def _wire(member: CollaborationMember) -> dict[str, Any]:
    return {
        "role": member.role,
        "session_id": member.member_session_id or "",
        "task": member.task,
        "status": member.status,
        "created_at": member.created_at.isoformat() if member.created_at else None,
        "updated_at": member.updated_at.isoformat() if member.updated_at else None,
    }


async def _publish_members(parent_session_id: str, members: list[dict[str, Any]]) -> None:
    from app.services.chat import chat_stream_bus

    turn = await chat_stream_bus.active_turn(parent_session_id)
    if turn is None:
        logger.info("协作变更无活跃回合，仅落库 session_id=%s", parent_session_id)
        return
    await chat_stream_bus.publish(
        turn["turn_id"],
        event="collaboration_updated",
        data={"session_id": parent_session_id, "members": members},
    )
    logger.info(
        "协作帧已发布 session_id=%s turn_id=%s members=%s",
        parent_session_id,
        turn["turn_id"],
        len(members),
    )


async def _final_answer_from_done(data: dict[str, Any]) -> str:
    """从 done 帧的权威消息快照取最后一条非空 assistant 正文，作为成员结论。"""
    messages = data.get("messages")
    if not isinstance(messages, list):
        return ""
    for message in reversed(messages):
        if not isinstance(message, dict):
            continue
        if message.get("role") != "assistant" or message.get("kind") not in (None, "message"):
            continue
        content = message.get("content")
        if isinstance(content, str) and content.strip():
            return content.strip()
    return ""


async def _run_member(
    *,
    parent_session_id: str,
    role: str,
    instruction: str,
    task: str,
    overall_task: str,
    provider: str,
    model: str,
    thinking_enabled: bool,
    web_search_enabled: bool,
    owner_user_id: int | None,
    adk_user_id: str,
    agent_id: str | None,
    builtin_tools_override: list[str] | None = None,
    on_session_created: Any = None,
) -> dict[str, Any]:
    """建子会话 + 起后台回合 + 等终态，返回 {role, session_id, answer, status}。"""
    from app.services.chat import chat_service, chat_stream_orchestrator, chat_stream_bus

    member_task = task or overall_task
    dispatch_prompt = (
        f"你是协作团队的一员，负责「{role}」角色。\n\n"
        f"职责与要求：{instruction}\n\n"
        f"本路任务：{member_task}"
    )
    async with SessionLocal() as db:
        child = await chat_service.create_session(
            db,
            title=f"子代理 · {role}",
            provider=provider,
            model=model,
            agent_id=agent_id or "",
            user_id=adk_user_id,
            owner_user_id=owner_user_id,
            thinking_enabled=thinking_enabled,
            web_search_enabled=web_search_enabled,
            audit_action="session.create",
            audit_detail_extra={"parent_session_id": parent_session_id, "role": role},
        )
        child_session_id = child.id

    # 立刻回填：胶囊与新页面要在子回合"运行中"就能找到这个 session。
    if on_session_created is not None:
        await on_session_created(child_session_id)

    logger.info(
        "子代理会话已创建 parent=%s member=%s role=%s model=%s/%s",
        parent_session_id,
        child_session_id,
        role,
        provider,
        model,
    )
    turn_id = await chat_stream_orchestrator.begin_streamed_turn(
        session_id=child_session_id,
        content=dispatch_prompt,
        provider=provider,
        model=model,
        client_message_id=None,
        thinking_enabled=thinking_enabled,
        web_search_enabled=web_search_enabled,
        attachment_ids=[],
        locale=None,
        mentions=None,
        owner_uid=owner_user_id,
        # 子代理是无人值守的一次性任务：不带建议问题块（否则会流到右侧面板），
        # 也不带统筹类工具（只做本路取证）。
        builtin_tools_override=builtin_tools_override,
        include_followups=False,
    )
    answer = ""
    status = "failed"
    try:
        async for stream_id, event, data in chat_stream_bus.subscribe(
            turn_id, last_id="0-0"
        ):
            if event == "done":
                answer = await _final_answer_from_done(data)
                status = "done"
                break
            if event == "error":
                answer = f"子代理执行失败：{data.get('error', '未知错误')}"
                status = "failed"
                break
    except Exception as exc:  # noqa: BLE001 - 订阅异常也必须收口成员状态
        logger.exception("子代理帧流订阅失败 member=%s", child_session_id)
        answer = f"子代理执行异常：{exc}"
        status = "failed"

    logger.info(
        "子代理回合结束 parent=%s member=%s status=%s answer_len=%s",
        parent_session_id,
        child_session_id,
        status,
        len(answer),
    )
    return {
        "role": role,
        "session_id": child_session_id,
        "answer": answer,
        "status": status,
    }


async def delegate_task(
    members_json: str, task: str = "", tool_context: Any = None
) -> dict:
    """把任务分给若干子代理并行或串行推进，返回各路的最终结论。

    members_json: JSON 数组，每项 {role, instruction, mode?, task?}。
      role 是角色名，instruction 写职责边界与要求，mode 取 parallel（默认）或 serial，
      task 是该路的具体任务（缺省则用整体 task）。
    task: 整体任务描述，作为各路缺省任务。
    """

    parent_session_id = _session_id(tool_context)
    if not parent_session_id:
        raise ValueError("delegate_task 需要会话上下文")
    members = _parse_members(members_json)
    if not task.strip() and not any(member["task"] for member in members):
        raise ValueError("task 与各成员的 task 不能全为空")

    async with SessionLocal() as db:
        parent = await db.get(ChatSession, parent_session_id)
        if parent is None:
            raise LookupError(f"会话不存在: {parent_session_id}")
        provider = parent.provider
        model = parent.model
        thinking_enabled = parent.thinking_enabled
        web_search_enabled = parent.web_search_enabled
        owner_user_id = parent.owner_user_id
        adk_user_id = parent.adk_user_id
        agent_id = parent.agent_id

    # 子代理只做本路取证：剔除统筹类工具，结构上杜绝子代理再派子代理或另建任务列表
    # （子代理继承父助理的提示词与工具白名单，不隔离就会自我定位成统筹者）。
    member_builtin_tools = await _member_builtin_tools(agent_id)

    rows: list[CollaborationMember] = []
    async with SessionLocal() as db:
        for member in members:
            row = CollaborationMember(
                parent_session_id=parent_session_id,
                # 子会话 id 在 _run_member 创建后回填；占位期留空避免违反 FK。
                member_session_id=None,
                role=member["role"],
                task=member["task"] or task,
                status="running",
            )
            db.add(row)
            rows.append(row)
        await db.commit()
        for row in rows:
            await db.refresh(row)

    payload = [_wire(row) for row in rows]
    await _publish_members(parent_session_id, payload)
    logger.info(
        "协作已派发 parent=%s members=%s task=%s",
        parent_session_id,
        [m["role"] for m in members],
        task,
    )

    async def run_one(member: dict[str, str], row: CollaborationMember) -> dict[str, Any]:
        # 会话一建成就回填并推帧：胶囊与新页面在子回合"运行中"即可找到 session。
        async def on_session_created(child_session_id: str) -> None:
            async with SessionLocal() as db:
                fresh = await db.get(CollaborationMember, row.id)
                if fresh is not None:
                    fresh.member_session_id = child_session_id
                    await db.commit()
                current = (
                    await db.execute(
                        select(CollaborationMember)
                        .where(CollaborationMember.parent_session_id == parent_session_id)
                        .order_by(CollaborationMember.created_at)
                    )
                ).scalars().all()
                await _publish_members(parent_session_id, [_wire(r) for r in current])

        result = await _run_member(
            parent_session_id=parent_session_id,
            role=member["role"],
            instruction=member["instruction"],
            task=member["task"],
            overall_task=task,
            provider=provider,
            model=model,
            thinking_enabled=thinking_enabled,
            web_search_enabled=web_search_enabled,
            owner_user_id=owner_user_id,
            adk_user_id=adk_user_id,
            agent_id=agent_id,
            builtin_tools_override=member_builtin_tools,
            on_session_created=on_session_created,
        )
        async with SessionLocal() as db:
            fresh = await db.get(CollaborationMember, row.id)
            if fresh is not None:
                fresh.member_session_id = result["session_id"]
                fresh.status = result["status"]
                await db.commit()
                await db.refresh(fresh)
                # 成员一结束立即推终态：否则前端仍按 running 累计时间，
                # 显示会一直涨到主模型汇总完（远大于真实子代理耗时）。
                current = (
                    await db.execute(
                        select(CollaborationMember)
                        .where(CollaborationMember.parent_session_id == parent_session_id)
                        .order_by(CollaborationMember.created_at)
                    )
                ).scalars().all()
                await _publish_members(parent_session_id, [_wire(r) for r in current])
        return result

    # 同一 mode 的连续成员成组：parallel 组内 gather 并发，serial 组按声明顺序逐个跑。
    groups: list[tuple[str, list[tuple[dict[str, str], CollaborationMember]]]] = []
    for member, row in zip(members, rows):
        if groups and groups[-1][0] == member["mode"]:
            groups[-1][1].append((member, row))
        else:
            groups.append((member["mode"], [(member, row)]))

    results: list[dict[str, Any]] = []
    for mode, group in groups:
        if mode == "parallel":
            results.extend(await asyncio.gather(*(run_one(m, r) for m, r in group)))
        else:
            for member, row in group:
                results.append(await run_one(member, row))

    # 终态帧也从 DB 读权威行，带上 created_at/updated_at（手工拼字段会丢时间戳，
    # 前端据此算耗时就会显示"—"）。
    async with SessionLocal() as db:
        final_rows = (
            await db.execute(
                select(CollaborationMember)
                .where(CollaborationMember.parent_session_id == parent_session_id)
                .order_by(CollaborationMember.created_at)
            )
        ).scalars().all()
        await _publish_members(parent_session_id, [_wire(row) for row in final_rows])
    return {
        "status": "ok",
        "task": task,
        "results": [
            {
                "role": result["role"],
                "session_id": result["session_id"],
                "status": result["status"],
                "answer": result["answer"],
            }
            for result in results
        ],
    }
