"""多智能体协作工具：把任务拆给多路子代理，各自在独立会话里异步跑完。

子代理是真正的 chat session：用 begin_streamed_turn 起后台回合，帧自动进该会话
的 turn stream 并落库，前端右侧面板与跨页面恢复直接复用现有链路。

异步编排（对齐 ZCode 的体验闭环）：
- delegate_task 只派发、立即返回 dispatched，主回合不必等子代理跑完；
- 子代理在后台跑，assistant 正文增量写 CollaborationMember.result（边跑边落，失败也不丢）；
- 每个成员终态更新 DB 并推帧（无活跃父回合时走 notification_bus，主空闲也能更新胶囊）；
- 同批成员全部终态后，把结论拼成内部消息入主会话队列，起新回合让主 LLM 汇总。

生命周期（stop/status/result）由 subagent_management.py 的三个工具提供，主 LLM 按需调用。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Any

from sqlalchemy import select

from app.common.async_util import spawn_tracked
from app.db import SessionLocal
from app.models.chat import ChatSession
from app.models.collaboration import CollaborationMember

logger = logging.getLogger(__name__)

_VALID_MODES = frozenset({"parallel", "serial"})

# 统筹类内置工具：只属于主助理（拆解、派发、记录推进、管生命周期）。
# 子代理拿到它们就会自我定位成统筹者，衍生递归委派与任务列表互相覆盖。
_COORDINATION_TOOLS = frozenset(
    {
        "delegate_task",
        "update_plan",
        "mark_plan_item",
        "clear_plan",
        "stop_subagent",
        "get_subagent_status",
        "get_subagent_result",
    }
)

# 子代理终态集合；stopped/superseded 也算终态（用于「全部完成」判定）。
_TERMINAL_STATUSES = frozenset({"done", "failed", "stopped", "superseded"})

# 内部汇总消息的用户侧展示文案（落库为 kind=collab_summary，前端不渲染成用户气泡）。
_SUMMARY_PROMPT = (
    "【协作完成通知】你先前派发的子任务已全部结束。以下是各路结论，请交叉核对、"
    "指出分歧与未覆盖范围，给出综合结论；不要再派发同样的子任务。\n\n"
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
        "result": member.result or "",
        "error": member.error or "",
        "stop_reason": member.stop_reason or "",
        "dispatch_id": member.dispatch_id,
        "created_at": member.created_at.isoformat() if member.created_at else None,
        "updated_at": member.updated_at.isoformat() if member.updated_at else None,
    }


async def _publish_members(
    parent_session_id: str,
    members: list[dict[str, Any]],
    owner_uid: int | None = None,
) -> None:
    """推协作变更：父回合活跃时走 turn stream；否则走通知总线（主空闲也能更新）。"""
    from app.services.chat import chat_stream_bus
    from app.services.platform import notification_bus

    turn = await chat_stream_bus.active_turn(parent_session_id)
    if turn is not None:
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
        return
    # 主回合已结束（异步派发常态）：走通知总线，前端据此重拉权威状态。
    if owner_uid is not None:
        await notification_bus.publish(
            owner_uid,
            kind="collaboration_updated",
            payload={"session_id": parent_session_id, "members": members},
        )
    logger.info(
        "协作变更无活跃回合，已走通知总线 session_id=%s members=%s",
        parent_session_id,
        len(members),
    )


async def _current_members(parent_session_id: str) -> list[dict[str, Any]]:
    async with SessionLocal() as db:
        rows = (
            await db.execute(
                select(CollaborationMember)
                .where(CollaborationMember.parent_session_id == parent_session_id)
                .order_by(CollaborationMember.created_at)
            )
        ).scalars().all()
        return [_wire(row) for row in rows]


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


async def _append_result(row_id: int, text: str) -> None:
    """增量追加成员结论（边跑边落）：只追加非空片段，失败前的结果也保留。"""
    if not text:
        return
    async with SessionLocal() as db:
        row = await db.get(CollaborationMember, row_id)
        if row is None:
            return
        row.result = (row.result or "") + text
        await db.commit()


async def _set_member_final(
    row_id: int,
    *,
    status: str,
    error: str = "",
    stop_reason: str | None = None,
    member_session_id: str | None = None,
) -> None:
    async with SessionLocal() as db:
        row = await db.get(CollaborationMember, row_id)
        if row is None:
            return
        if member_session_id is not None:
            row.member_session_id = member_session_id
        # stopped/superseded 是粘性终态：子回合随后收口的 done/error 不得覆盖停止语义。
        if row.status in ("stopped", "superseded") and status in ("done", "failed"):
            await db.commit()
            return
        row.status = status
        if error:
            row.error = error
        # 停止原因只写一次：工具停止（model）先到，后续 done(stopped) 的 user 不覆盖。
        if stop_reason is not None and not row.stop_reason:
            row.stop_reason = stop_reason
        await db.commit()


async def _run_member_async(
    *,
    row_id: int,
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
    builtin_tools_override: list[str] | None,
) -> None:
    """后台跑一个子代理：起会话、起回合、边跑边落正文、终态写库推帧。"""
    from app.services.chat import chat_service, chat_stream_orchestrator, chat_stream_bus

    member_task = task or overall_task
    dispatch_prompt = (
        f"你是协作团队的一员，负责「{role}」角色。\n\n"
        f"职责与要求：{instruction}\n\n"
        f"本路任务：{member_task}"
    )
    try:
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
        # 会话一建成就回填并推帧：胶囊与新页面在子回合"运行中"就能找到 session。
        await _set_member_final(row_id, status="running", member_session_id=child_session_id)
        await _publish_members(parent_session_id, await _current_members(parent_session_id), owner_user_id)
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
            # 子代理是无人值守的一次性任务：不带建议问题块，也不带统筹类工具。
            builtin_tools_override=builtin_tools_override,
            include_followups=False,
        )

        done_answer = ""
        # 边跑边落要节流：assistant_delta 是逐片段帧，逐帧写库会打爆 DB。
        # 攒够约 1.5s 或 300 字再落一次；终态用 done 帧权威全文覆盖。
        pending: list[str] = []
        last_flush = time.monotonic()

        async def flush_result(force: bool = False) -> None:
            nonlocal last_flush
            if not pending:
                return
            joined = "".join(pending)
            if not force and len(joined) < 300 and time.monotonic() - last_flush < 1.5:
                return
            pending.clear()
            last_flush = time.monotonic()
            await _append_result(row_id, joined)

        async for stream_id, event, data in chat_stream_bus.subscribe(turn_id, last_id="0-0"):
            if event == "assistant_delta":
                pending.append(str(data.get("delta", "") or ""))
                await flush_result()
            elif event == "done":
                await flush_result(force=True)
                stopped = bool(data.get("stopped"))
                done_answer = await _final_answer_from_done(data)
                # done 帧是权威全文，用它覆盖增量拼接（避免 partial/终包重复或遗漏）。
                if done_answer:
                    async with SessionLocal() as db:
                        row = await db.get(CollaborationMember, row_id)
                        if row is not None:
                            row.result = done_answer
                            await db.commit()
                if stopped:
                    # 子会话被停止（UI 停止或外部中断）：done 帧带 stopped=True，
                    # 成员必须记为 stopped 而不是正常完成；停止前的部分结论保留。
                    await _set_member_final(
                        row_id, status="stopped", stop_reason="user"
                    )
                else:
                    await _set_member_final(row_id, status="done")
                break
            elif event == "error":
                await flush_result(force=True)
                await _set_member_final(
                    row_id, status="failed", error=str(data.get("error", "未知错误"))
                )
                break
        logger.info(
            "子代理回合结束 parent=%s member=%s role=%s status=done",
            parent_session_id,
            child_session_id,
            role,
        )
    except asyncio.CancelledError:
        # 后台任务被取消（如服务停止）：记 stopped，保留已落的部分结论。
        await _set_member_final(row_id, status="stopped", stop_reason="interrupted")
        logger.info("子代理被取消 parent=%s role=%s", parent_session_id, role)
        raise
    except Exception as exc:  # noqa: BLE001 - 后台异常必须收口成员状态，否则永远 running
        logger.exception("子代理后台执行失败 parent=%s role=%s", parent_session_id, role)
        await _set_member_final(row_id, status="failed", error=str(exc))
    finally:
        # 收口阶段任何一步失败都不能抛出：这是后台任务，未捕获异常会丢成员终态。
        try:
            await _publish_members(
                parent_session_id,
                await _current_members(parent_session_id),
                owner_user_id,
            )
        except Exception:  # noqa: BLE001 - 推帧失败不影响落库与汇总
            logger.exception("协作帧发布失败 parent=%s role=%s", parent_session_id, role)
        try:
            await _maybe_trigger_summary(parent_session_id)
        except Exception:  # noqa: BLE001 - 汇总触发失败只记日志，不拖垮后台任务
            logger.exception("协作汇总触发失败 parent=%s role=%s", parent_session_id, role)


async def _maybe_trigger_summary(parent_session_id: str) -> None:
    """同批成员全部终态后，驱动主会话的汇总新回合（对齐 ZCode completion notification）。

    主会话空闲：直接 begin_streamed_turn 起汇总回合；
    主会话忙（用户又发了消息）：入队排队，当前回合结束后依次消费，不踩踏并发。
    """
    from app.services.chat import chat_stream_orchestrator, turn_input_queue

    async with SessionLocal() as db:
        rows = (
            await db.execute(
                select(CollaborationMember)
                .where(CollaborationMember.parent_session_id == parent_session_id)
                .order_by(CollaborationMember.created_at, CollaborationMember.id)
            )
        ).scalars().all()
        if not rows:
            return
        # 只处理最近一个 dispatch_id 批次（旧批次已终态，不重复触发）。
        dispatch_id = rows[-1].dispatch_id
        batch = [row for row in rows if row.dispatch_id == dispatch_id]
        if not batch or any(row.status not in _TERMINAL_STATUSES for row in batch):
            return
        # 进程内去重：同一 dispatch 只触发一次（跨 worker 由队列 FIFO + 批次去重兜底）。
        if dispatch_id in _SUMMARIZED_DISPATCHES:
            return
        if len(_SUMMARIZED_DISPATCHES) > 1000:
            # 成员终态后不会再回调本函数，清空不会让旧批次重复触发。
            _SUMMARIZED_DISPATCHES.clear()
        _SUMMARIZED_DISPATCHES.add(dispatch_id)
        task_hint = next((row.task for row in batch if row.task), "")
        lines = [
            f"- 【{row.role}】{row.status}：{row.result or row.error or '（无结论）'}"
            for row in batch
        ]
        summary_content = _SUMMARY_PROMPT + f"整体任务：{task_hint}\n" + "\n".join(lines)
        parent = await db.get(ChatSession, parent_session_id)
        if parent is None:
            return
        owner = parent.owner_user_id

    busy = await chat_stream_orchestrator.is_turn_busy(parent_session_id)
    if not busy:
        # 主会话空闲：直接起汇总回合。check 与 start_turn 之间用户可能抢先发消息，
        # 抢不到回合（ValueError=已有活跃回合）就回退到入队，不丢汇总。
        try:
            await chat_stream_orchestrator.begin_streamed_turn(
                session_id=parent_session_id,
                content=summary_content,
                provider=None,
                model=None,
                client_message_id=None,
                thinking_enabled=False,
                web_search_enabled=False,
                attachment_ids=[],
                locale=None,
                mentions=None,
                owner_uid=owner,
                source="collab_summary",
                message_kind="collab_summary",
            )
            logger.info(
                "协作汇总回合已起 parent=%s dispatch=%s members=%s",
                parent_session_id,
                dispatch_id,
                len(batch),
            )
            return
        except ValueError:
            logger.info(
                "汇总回合被并发占用，转排队 parent=%s dispatch=%s",
                parent_session_id,
                dispatch_id,
            )
    # 主会话正在跑（或刚被抢占）：入队，等当前回合结束按序消费。
    await turn_input_queue.enqueue(
        parent_session_id,
        content=summary_content,
        provider=None,
        model=None,
        thinking_enabled=False,
        web_search_enabled=False,
        attachment_ids=[],
        mentions=[],
        owner_uid=owner,
        message_kind="collab_summary",
        source="collab_summary",
    )
    logger.info(
        "协作汇总已入队 parent=%s dispatch=%s members=%s",
        parent_session_id,
        dispatch_id,
        len(batch),
    )


# 进程内去重：同一 dispatch 只触发一次汇总。
_SUMMARIZED_DISPATCHES: set[str] = set()


async def delegate_task(
    members_json: str, task: str = "", tool_context: Any = None
) -> dict:
    """把任务分给若干子代理异步推进，立即返回派发确认（不阻塞主回合）。

    members_json: JSON 数组，每项 {role, instruction, mode?, task?}。
      role 是角色名，instruction 写职责边界与要求，mode 取 parallel（默认）或 serial，
      task 是该路的具体任务（缺省则用整体 task）。
    task: 整体任务描述，作为各路缺省任务。

    返回 dispatched 确认；子任务在后台跑，全部完成后系统自动起汇总回合。
    主助理可用 get_subagent_status / get_subagent_result / stop_subagent 管理生命周期。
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

    # 子代理只做本路取证：剔除统筹类工具，结构上杜绝子代理再派子代理或另建任务列表。
    member_builtin_tools = await _member_builtin_tools(agent_id)

    dispatch_id = str(uuid.uuid4())
    rows: list[CollaborationMember] = []
    async with SessionLocal() as db:
        for member in members:
            row = CollaborationMember(
                parent_session_id=parent_session_id,
                member_session_id=None,
                role=member["role"],
                task=member["task"] or task,
                dispatch_id=dispatch_id,
                status="running",
            )
            db.add(row)
            rows.append(row)
        await db.commit()
        for row in rows:
            await db.refresh(row)
        row_ids = [row.id for row in rows]

    await _publish_members(parent_session_id, await _current_members(parent_session_id), owner_user_id)
    logger.info(
        "协作已异步派发 parent=%s dispatch=%s members=%s",
        parent_session_id,
        dispatch_id,
        [m["role"] for m in members],
    )

    # 后台派发：组间按声明顺序；parallel 组内并发、serial 组内串行。
    # 整个编排放进一个后台任务，工具立即返回（不阻塞主回合）。
    groups: list[tuple[str, list[tuple[dict[str, str], int]]]] = []
    for member, row_id in zip(members, row_ids):
        if groups and groups[-1][0] == member["mode"]:
            groups[-1][1].append((member, row_id))
        else:
            groups.append((member["mode"], [(member, row_id)]))

    async def dispatch_all() -> None:
        for mode, group in groups:
            if mode == "parallel":
                await asyncio.gather(
                    *(
                        _run_member_async(
                            row_id=row_id,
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
                        )
                        for member, row_id in group
                    )
                )
            else:
                for member, row_id in group:
                    await _run_member_async(
                        row_id=row_id,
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
                    )

    spawn_tracked(dispatch_all())

    return {
        "status": "dispatched",
        "dispatch_id": dispatch_id,
        "task": task,
        "members": [
            {"role": m["role"], "mode": m["mode"], "task": m["task"] or task}
            for m in members
        ],
        "message": (
            "已派发子任务，正在后台异步执行。本回合无需等待；"
            "可用 get_subagent_status 查进度、get_subagent_result 取结论、"
            "stop_subagent 中途停止。全部完成后系统会自动起汇总回合。"
        ),
    }
