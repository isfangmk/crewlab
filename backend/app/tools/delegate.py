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

from sqlalchemy import select, update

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
        "send_subagent_instruction",
    }
)

# 子代理终态集合（用于「全部完成」判定）。
_TERMINAL_STATUSES = frozenset({"done", "failed", "stopped"})

# 内部汇总消息的用户侧展示文案（落库为 kind=collab_summary，前端不渲染成用户气泡）。
_SUMMARY_PROMPT = (
    "【协作完成通知】你先前派发的子任务已全部结束。以下是各路交付物，请交叉核对、"
    "指出分歧与未覆盖范围，给出综合结论；不要再派发同样的子任务。\n\n"
)

_SUMMARY_RULES = """\
汇总要求：
- 交叉核对各路交付物：不同来源结论矛盾时指出矛盾与各自证据，不要擅自抹平；找不到矛盾的也要说明两路是否真的独立。
- 区分「已验证」与「未确认」：status=unconfirmed 的发现保留并标注，不能当作已确认的事实陈述；各路的【未覆盖】范围要合并进你的结论里。
- 关键结论必须能追溯到某一路的具体证据（位置、命令、输出）；没有证据支撑的部分明确标注为未验证。
- 你的回复就是用户看到的最终答复，按下面四段输出，不要写各路的排查过程：
  【综合结论】2~3 句回答用户最初的问题；
  【发现与证据】逐条列出结论，标明来自哪一路、证据是什么、是否已验证；
  【已验证】实际做过哪些检查与复核；
  【未覆盖】哪些没查、为什么。
- 不要重复派发同样的子任务。"""

# 交付契约：子代理的最终消息就是主助理汇总时拿到的唯一素材，对齐 ZCode 的
# WorkflowReport 四段式（conclusion/findings/verified/notCovered）：
#   结论    2~3 句回答被问到的问题
#   发现    逐条事实，每条带证据（where/what/evidence）与验证状态
#   已验证  实际跑了哪些检查、读了哪些证据
#   未覆盖  没查什么、为什么（区分「没发现问题」与「根本没看」）
# 排查步骤、工具调用过程、试错与中间产物一律不写——那些留在子会话里供人回看。
# 补充指令回合同样按此契约输出完整交付物（不只回增量），主助理据此整体替换
# 本路结论，不会把新旧两稿拼在一起。
_DELIVERY_CONTRACT = """\
交付要求：你的最终回复就是主助理汇总时拿到的唯一素材，严格按下面四段输出，不要写排查步骤、工具调用过程、试错过程或中间产物：

【结论】
2~3 句直接回答本路被问到的问题。

【发现】
逐条列出本路查到的事实，每条包含：
- 位置/对象：文件路径（带行号，如 src/a.ts:42）、接口名、指标名、记录 id
- 事实：一句话说清是什么
- 证据：支撑这条事实的具体内容（读到的原文、命令与输出）
- 状态：verified（已被独立检查或确定性命令确认）/ unconfirmed（无法确认或未尝试）
- 影响：low / medium / high（数据丢失、崩溃、错误结论才算 high）

【已验证】
本路实际做了什么检查：跑过的命令、读过的文件或数据源。

【未覆盖】
本路没看什么、查不了什么、为什么（缺工具、缺权限、需要只有用户才有信息）。
never 用于「有检查但嫌慢没做」这种情况——那种要么去做，要么在结论里说明结论未经核实。

若中途收到补充要求：按新要求重新给出完整的四段交付物，不要只回增量部分。
用用户本轮对话所用的语言书写。"""


async def _member_builtin_tools(agent_id: str | None) -> list[str]:
    """子代理的内置工具名单：继承父助理，剔除统筹类工具。

    返回的是受限名单，永不返回 None——None 会让子代理继承父助理全量工具
    （含 delegate_task），重新打开递归委派。父助理没配内置工具、或查询失败时，
    降到不含统筹工具的最小安全集合，由调用方把子会话约束在取证能力内。
    """

    # 查询失败时的兜底集合：从父助理默认名单里剔除统筹工具，保证取证可用
    # 又无法再派子代理、重置任务列表或停下自己。
    from app.tools.builtin_names import all_builtin_tool_names

    fallback = [name for name in all_builtin_tool_names() if name not in _COORDINATION_TOOLS]
    if not agent_id:
        logger.warning("子代理工具名单：父会话无 agent_id，降级为最小安全集合")
        return fallback
    from app.services.agent import agent_service

    try:
        async with SessionLocal() as db:
            agent = await agent_service.get_agent(db, agent_id)
    except Exception as exc:  # noqa: BLE001 - 查询失败必须 fail-closed，不能继承全量工具
        logger.exception(
            "子代理工具名单查询失败，降级为最小安全集合 agent_id=%s fallback=%s error=%s",
            agent_id,
            fallback,
            exc,
        )
        return fallback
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
    """从 done 帧的权威消息快照取**本回合**的成员交付物。

    两个要点：
    1. 快照是子会话的全部历史消息，不只本回合。补充指令回合若产出太短，
       往前找会捞到上一轮的旧交付物，把新产出覆盖掉。回合边界用「最后一条
       user 消息」定位——本回合的 user 消息（派发指令或补充指令）之后全是
       本回合产出。
    2. 一个回合可能有多个 assistant 气泡（工具调用会切气泡）。交付契约的
       四段可能跨气泡，所以要把本回合的正文气泡都拼起来，不能只取最后一条。
    """

    messages = data.get("messages")
    if not isinstance(messages, list):
        return ""
    # 定位本回合起点：最后一条 user 消息。
    start = 0
    for index, message in enumerate(messages):
        if isinstance(message, dict) and message.get("role") == "user":
            start = index + 1
    parts: list[str] = []
    for message in messages[start:]:
        if not isinstance(message, dict):
            continue
        if message.get("role") != "assistant" or message.get("kind") not in (None, "message"):
            continue
        content = message.get("content")
        if not isinstance(content, str):
            continue
        text = content.strip()
        if not text:
            continue
        parts.append(text)
    if not parts:
        return ""
    # 多气泡拼接；单气泡就是它本身。
    return "\n\n".join(parts)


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


async def _replace_result(row_id: int, text: str) -> None:
    """用权威全文覆盖成员结论（终态帧口径，避免增量拼接重复或遗漏）。"""

    if not text:
        return
    async with SessionLocal() as db:
        row = await db.get(CollaborationMember, row_id)
        if row is None:
            return
        row.result = text
        await db.commit()


async def _await_turn_slot_free(child_session_id: str, *, timeout: float = 15.0) -> bool:
    """等子会话的回合登记释放，再起新回合。释放返回 True，超时返回 False。

    done 帧是在 orchestrator 的 finally（finish_turn）之前发出的：收到 done 就
    立刻起新回合会撞上「会话已有进行中的回合」。这里等到登记释放再起。
    超时必须放弃（调用方不硬闯），否则起回合失败会连带丢掉上一轮交付物。
    """

    from app.services.chat import chat_stream_bus

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        turn = await chat_stream_bus.active_turn(child_session_id)
        if turn is None:
            return True
        await asyncio.sleep(0.1)
    logger.warning("等待子会话回合槽位释放超时 session_id=%s", child_session_id)
    return False


async def _clear_result(row_id: int) -> None:
    """清空成员结论：新一轮开始时用。

    补充指令回合产出的是成员的最新结论（要求改了，产出也跟着改），不是增量：
    与上一轮拼接会得到「旧稿+新稿」的重复内容。历史全文仍在子会话里可查。
    """

    async with SessionLocal() as db:
        row = await db.get(CollaborationMember, row_id)
        if row is None:
            return
        row.result = None
        await db.commit()


async def _restore_prev_result(row_id: int, text: str) -> None:
    """把上一轮结论写回成员行（覆盖本回合未完成的增量）。

    调用方已判定本回合不产出权威交付物（被打断/停止/失败），此时 result 里只可能
    是本回合的半句增量，必须无条件覆盖回上一轮结论。无条件写入是刻意的：调用点
    就是唯一的判定处，不在函数里再猜「是否已有新结论」。
    """

    if not text:
        return
    async with SessionLocal() as db:
        row = await db.get(CollaborationMember, row_id)
        if row is None:
            return
        row.result = text
        await db.commit()


async def _take_pending_instruction(row_id: int) -> str:
    """原子取走成员行上待执行的补充指令（取走即清空，避免重复执行）。

    行锁串行化「读+清空」：写入方是条件 UPDATE，会等锁释放后才落库，
    因此不会出现刚写的指令被这里清掉。
    """

    async with SessionLocal() as db:
        row = (
            await db.execute(
                select(CollaborationMember)
                .where(CollaborationMember.id == row_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if row is None or not row.pending_instruction:
            await db.rollback()
            return ""
        text = row.pending_instruction
        row.pending_instruction = None
        await db.commit()
        return text


async def _finish_member_if_idle(row_id: int) -> bool:
    """没有待执行补充指令时把成员收口为 done；返回是否真的收口了。

    条件更新与「写入补充指令」互斥：指令先落库则此处不收口（成员会再取一次），
    收口先发生则写入方看到 status 已非 running 而拒绝。
    """

    async with SessionLocal() as db:
        result = await db.execute(
            update(CollaborationMember)
            .where(CollaborationMember.id == row_id)
            .where(CollaborationMember.status == "running")
            .where(CollaborationMember.pending_instruction.is_(None))
            .values(status="done")
        )
        await db.commit()
        return bool(result.rowcount)


async def _write_member_session(row_id: int, session_id: str) -> None:
    """只回填子会话 id，不写状态——避免覆盖并发到达的停止语义。"""

    async with SessionLocal() as db:
        row = await db.get(CollaborationMember, row_id)
        if row is None:
            return
        row.member_session_id = session_id
        await db.commit()


async def _member_is_active(
    row_id: int,
    *,
    parent_session_id: str,
    role: str,
    owner_user_id: int | None,
    phase: str,
) -> bool:
    """起回合前重新读取成员状态；已停止/终态则记日志并拒绝启动。

    停止工具把状态写成 stopped 后，后台协程可能还在建会话/等槽位；若只靠写入
    时的状态保护，执行仍会继续烧 token。每个不可逆动作前都重新校验一次权威状态。
    """
    async with SessionLocal() as db:
        row = await db.get(CollaborationMember, row_id)
        status = row.status if row is not None else "missing"
        reason = (row.stop_reason or "") if row is not None else ""
    if status == "running":
        return True
    logger.info(
        "子代理已终态，跳过起回合 uid=%s member=%s parent=%s role=%s phase=%s status=%s reason=%s",
        owner_user_id,
        row_id,
        parent_session_id,
        role,
        phase,
        status,
        reason,
    )
    return False


async def _set_member_final(
    row_id: int,
    *,
    status: str,
    error: str = "",
    stop_reason: str | None = None,
) -> None:
    """写成员终态：只写状态与原因，不再兜底保护被覆盖的 DB 值。

    停止语义由起回合前的状态校验保证：不该启动的回合根本不会启动，
    因此不需要靠粘性检查假装停止生效。
    """
    async with SessionLocal() as db:
        row = await db.get(CollaborationMember, row_id)
        if row is None:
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
        f"本路任务：{member_task}\n\n"
        f"{_DELIVERY_CONTRACT}"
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
        # 只回填会话 id：成员初始状态已是 running，重写状态会覆盖并发到达的停止。
        await _write_member_session(row_id, child_session_id)
        await _publish_members(parent_session_id, await _current_members(parent_session_id), owner_user_id)
        logger.info(
            "子代理会话已创建 parent=%s member=%s role=%s model=%s/%s",
            parent_session_id,
            child_session_id,
            role,
            provider,
            model,
        )

        # 边跑边落要节流：assistant_delta 是逐片段帧，逐帧写库会打爆 DB。
        # 攒够约 1.5s 或 300 字再落一次；终态用 done 帧权威全文覆盖或还原上一轮结论。
        pending: list[str] = []
        last_flush = time.monotonic()
        # 补充指令会打断当前回合并起新回合：一个回合 done 不等于成员完成，
        # 要取走待执行的补充指令接着做（见 _take_pending_instruction）。
        current_turn_id = ""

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

        stopped = False
        failed = ""
        # 上一轮结论：第一个回合开始前从 DB 取（此刻 result 未被本回合增量污染）。
        # 后续补充回合在清库前取（见下方 _clear_result），被打断/失败时还原。
        async with SessionLocal() as db:
            first_row = await db.get(CollaborationMember, row_id)
            prev_result = (first_row.result or "") if first_row is not None else ""
        # 起回合前重新校验成员状态：会话创建期间可能已被 stop_subagent 停止。
        started = await _member_is_active(
            row_id,
            parent_session_id=parent_session_id,
            role=role,
            owner_user_id=owner_user_id,
            phase="起首个回合",
        )
        if started:
            current_turn_id = await chat_stream_orchestrator.begin_streamed_turn(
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
            # 起回合期间成员可能已被停止：立即中止刚起的回合，不烧 token。
            started = await _member_is_active(
                row_id,
                parent_session_id=parent_session_id,
                role=role,
                owner_user_id=owner_user_id,
                phase="首个回合启动后",
            )
            if not started:
                from app.services.chat.chat_stream_orchestrator import request_abort_local

                request_abort_local(child_session_id)

        while started:
            async for stream_id, event, data in chat_stream_bus.subscribe(
                current_turn_id, last_id="0-0"
            ):
                if event == "assistant_delta":
                    pending.append(str(data.get("delta", "") or ""))
                    await flush_result()
                elif event == "done":
                    await flush_result(force=True)
                    stopped = bool(data.get("stopped"))
                    interrupted = bool(data.get("interrupted"))
                    if interrupted and not stopped:
                        # 补充指令打断：done 正文只是本回合半句，不能覆盖上一轮完整交付物。
                        # 先把本回合追加的增量还原掉，result 回到未被污染的上一轮结论。
                        logger.info(
                            "子代理回合被补充指令打断，保留上一轮结论 parent=%s member=%s role=%s turn=%s",
                            parent_session_id,
                            child_session_id,
                            role,
                            current_turn_id,
                        )
                        await _restore_prev_result(row_id, prev_result)
                    else:
                        # 正常完成（或 stop 合成帧）：done 是权威全文，覆盖增量拼接。
                        done_answer = await _final_answer_from_done(data)
                        if done_answer:
                            await _replace_result(row_id, done_answer)
                        logger.info(
                            "子代理回合正常完成 parent=%s member=%s role=%s turn=%s answer_len=%s",
                            parent_session_id,
                            child_session_id,
                            role,
                            current_turn_id,
                            len(done_answer),
                        )
                    break
                elif event == "error":
                    await flush_result(force=True)
                    failed = str(data.get("error", "未知错误"))
                    break
            if stopped or failed:
                break
            # 本回合结束：取走待执行的补充指令，有则起新回合接着做；否则成员完成。
            followup = await _take_pending_instruction(row_id)
            if not followup:
                # 没有待执行指令才收口：条件更新与「写入补充指令」互斥，
                # 指令不会在收口竞态窗口里丢失。
                if await _finish_member_if_idle(row_id):
                    break
                # 竞态：有补充指令刚落库，再取一次接着做。
                followup = await _take_pending_instruction(row_id)
                if not followup:
                    break
            logger.info(
                "子代理收到补充指令，起新回合 parent=%s member=%s role=%s",
                parent_session_id,
                child_session_id,
                role,
            )
            # 上一回合的 done 帧早于 orchestrator 释放回合登记：等槽位空出来再起，
            # 否则会撞上「会话已有进行中的回合」。等不到就放弃这一轮补充指令：
            # 硬闯会因占用失败，丢掉上一轮已完成的交付物。
            if not await _await_turn_slot_free(child_session_id):
                logger.warning(
                    "子代理回合槽位未释放，放弃本轮补充指令 parent=%s member=%s role=%s",
                    parent_session_id,
                    child_session_id,
                    role,
                )
                await _restore_prev_result(row_id, prev_result)
                await _set_member_final(row_id, status="done")
                break
            # 等槽位期间成员可能已被停止：起回合前重新校验，避免烧 token。
            started = await _member_is_active(
                row_id,
                parent_session_id=parent_session_id,
                role=role,
                owner_user_id=owner_user_id,
                phase="起补充指令回合",
            )
            if not started:
                await _restore_prev_result(row_id, prev_result)
                break
            # 先起新回合，成功后才清旧结果：起回合失败（会话被占用等）时，
            # 旧交付物还在，不会因为「先清后起」而丢失。
            try:
                current_turn_id = await chat_stream_orchestrator.begin_streamed_turn(
                    session_id=child_session_id,
                    content=f"【补充指令】{followup}\n\n{_DELIVERY_CONTRACT}",
                    provider=provider,
                    model=model,
                    client_message_id=None,
                    thinking_enabled=thinking_enabled,
                    web_search_enabled=web_search_enabled,
                    attachment_ids=[],
                    locale=None,
                    mentions=None,
                    owner_uid=owner_user_id,
                    # 补充指令回合沿用子代理的受限工具，不给统筹类。
                    builtin_tools_override=builtin_tools_override,
                    include_followups=False,
                )
            except Exception as exc:  # noqa: BLE001 - 起回合失败不能丢上一轮交付物
                logger.exception(
                    "补充指令回合启动失败 parent=%s member=%s role=%s",
                    parent_session_id,
                    child_session_id,
                    role,
                )
                await _restore_prev_result(row_id, prev_result)
                await _set_member_final(row_id, status="failed", error=str(exc))
                failed = str(exc)
                break
            # 新回合的产出是成员的最新结论：清掉上一轮结论，避免拼接出
            # 「旧稿+新稿」的重复内容（历史全文仍在子会话里可查）。
            # 清之前取上一轮权威结论（此刻未被本回合增量污染），供新回合被打断时还原。
            async with SessionLocal() as db:
                prev_row = await db.get(CollaborationMember, row_id)
                prev_result = (prev_row.result or "") if prev_row is not None else ""
            await _clear_result(row_id)
            # 起回合期间成员可能已被停止：再次校验并立即中止刚起的回合，
            # 避免状态已 stopped 却继续烧 token（不写回 running 覆盖停止）。
            if not await _member_is_active(
                row_id,
                parent_session_id=parent_session_id,
                role=role,
                owner_user_id=owner_user_id,
                phase="补充指令回合启动后",
            ):
                from app.services.chat.chat_stream_orchestrator import request_abort_local

                request_abort_local(child_session_id)
                await _restore_prev_result(row_id, prev_result)
                failed = ""
                break
            await _publish_members(
                parent_session_id, await _current_members(parent_session_id), owner_user_id
            )
        if stopped:
            # 子会话被停止（UI 停止或外部中断）：done 帧带 stopped=True，
            # 成员必须记为 stopped 而不是正常完成；停止前的部分结论保留。
            # 待执行的补充指令一并丢弃：成员已停止，不能被重新拉起。
            async with SessionLocal() as db:
                row = await db.get(CollaborationMember, row_id)
                if row is not None and row.pending_instruction:
                    logger.info(
                        "子代理已停止，丢弃待执行补充指令 parent=%s role=%s",
                        parent_session_id,
                        role,
                    )
                    row.pending_instruction = None
                    await db.commit()
            await _restore_prev_result(row_id, prev_result)
            await _set_member_final(
                row_id, status="stopped", stop_reason="user"
            )
        elif failed:
            await _restore_prev_result(row_id, prev_result)
            await _set_member_final(row_id, status="failed", error=failed)
        logger.info(
            "子代理回合结束 parent=%s member=%s role=%s status=%s",
            parent_session_id,
            child_session_id,
            role,
            "stopped" if stopped else ("failed" if failed else "done"),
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


async def _pending_summary_batches(parent_session_id: str) -> list[str]:
    """已全部终态、但还没汇总过的批次 id（按派发先后）。

    不能只看最后一批：用户可能在第一批还在跑时就派了第二批，第一批先完成时
    若被当作「旧批次」跳过，它的交付物就永远送不到主助理。
    已汇总过的批次靠 Redis 完成标记排除（跨 worker 可见）。
    """

    from app.services.platform import redis_distributed

    async with SessionLocal() as db:
        rows = (
            await db.execute(
                select(CollaborationMember)
                .where(CollaborationMember.parent_session_id == parent_session_id)
                .order_by(CollaborationMember.created_at, CollaborationMember.id)
            )
        ).scalars().all()
    batches: dict[str, list[CollaborationMember]] = {}
    for row in rows:
        batches.setdefault(row.dispatch_id, []).append(row)
    pending: list[str] = []
    for dispatch_id, batch in batches.items():
        if not batch or any(row.status not in _TERMINAL_STATUSES for row in batch):
            continue
        if await redis_distributed.sync_flag(f"collab-summary-done:{dispatch_id}"):
            continue
        pending.append(dispatch_id)
    return pending


async def _maybe_trigger_summary(parent_session_id: str) -> None:
    """已终态的批次逐个驱动主会话的汇总新回合（对齐 ZCode completion notification）。

    主会话空闲：直接 begin_streamed_turn 起汇总回合；
    主会话忙（用户又发了消息）：入队排队，当前回合结束后依次消费，不踩踏并发。
    """
    from app.services.chat import chat_stream_orchestrator, turn_input_queue

    for dispatch_id in await _pending_summary_batches(parent_session_id):
        await _trigger_one_summary(parent_session_id, dispatch_id)


async def _trigger_one_summary(parent_session_id: str, dispatch_id: str) -> None:
    """为单个批次起汇总回合。

    跨 worker 去重分两步：
    - 「进行中」短 TTL 标记：防并发，只有拿到它的 worker 才去汇总；
    - 「已完成」标记：汇总动作**成功之后**才写。
    不能在动作前就写完成标记：中间任何失败（Redis 抖动、父会话不存在、
    起回合抛异常）都会把标记消耗掉，该批次就永远不会再汇总。
    """

    from app.services.chat import chat_stream_orchestrator, turn_input_queue
    from app.services.platform import redis_distributed

    # 进行中标记：短 TTL，worker 崩了也不会永久卡住这个批次。
    if not await redis_distributed.claim_flag(
        f"collab-summary-running:{dispatch_id}", ttl=60
    ):
        logger.info("协作汇总已被其他 worker 领取 parent=%s dispatch=%s", parent_session_id, dispatch_id)
        return

    async with SessionLocal() as db:
        rows = (
            await db.execute(
                select(CollaborationMember)
                .where(CollaborationMember.parent_session_id == parent_session_id)
                .where(CollaborationMember.dispatch_id == dispatch_id)
                .order_by(CollaborationMember.created_at, CollaborationMember.id)
            )
        ).scalars().all()
        batch = list(rows)
        if not batch or any(row.status not in _TERMINAL_STATUSES for row in batch):
            return
        task_hint = next((row.task for row in batch if row.task), "")
        # 各路交付物按 ZCode 的报告结构原样带上：结论/发现/已验证/未覆盖四段，
        # 主助理据此交叉核对，并保住 verified 与 notCovered 的区分。
        lines = [
            f"### 【{row.role}】{row.status}\n"
            f"{row.result or row.error or '（无结论）'}"
            for row in batch
        ]
        summary_content = (
            _SUMMARY_PROMPT
            + f"整体任务：{task_hint}\n\n"
            + "\n\n".join(lines)
            + "\n\n"
            + _SUMMARY_RULES
        )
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
            await redis_distributed.claim_flag(f"collab-summary-done:{dispatch_id}")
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
    # 动作成功后才写完成标记：入队失败会抛异常，完成标记不写，批次可重试。
    await redis_distributed.claim_flag(f"collab-summary-done:{dispatch_id}")
    logger.info(
        "协作汇总已入队 parent=%s dispatch=%s members=%s",
        parent_session_id,
        dispatch_id,
        len(batch),
    )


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
