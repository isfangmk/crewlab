"""对话回合后台生产编排：把 stream_session_message 的帧推到 Redis 帧总线。

浏览器聊天路径（POST /messages/stream）走这里：请求只负责建回合、起后台任务、
立即返回 turn_id；真正的 LLM 回合在后台跑，逐帧 publish 到 chat_stream_bus。
所有订阅者（含发起标签页）统一从 GET /events 读流，实现多标签页补发+续推。

为什么另起编排而不改 stream_session_message：后者有 3 个调用方（publish/
trigger/本模块的浏览器路径），都依赖它的"请求作用域内产出完整流"语义；保持它纯
生成器不变，只在浏览器路径加一层，兼容所有既有调用方。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal
from app.common.async_util import spawn_tracked
from app.request_context import set_session_id
from app.services.chat import chat_service, chat_stream_bus, turn_input_queue
from app.services.platform import notification_bus, redis_distributed

logger = logging.getLogger(__name__)

# 跨 worker 插话标志名前缀；turn_id 以「会话|回合」编码在后缀里，hook 据此精确匹配。
_INTERRUPT_PREFIX = "chat-interrupt:"


@dataclass(frozen=True)
class _TurnAbort:
    """一个活跃回合的中断通道：turn_id 是精确匹配键。"""

    turn_id: str
    event: asyncio.Event


# 插话真打断：会话 → 该会话所有活跃回合的中断通道（正常同一时刻一个）。
# event 是进程内对象，跨 worker 的中断请求经 Redis flag:signal 广播到本进程 hook。
_abort_events: dict[str, set[_TurnAbort]] = {}


def _fire_local_interrupt(session_id: str, turn_id: str | None = None) -> bool:
    """置位本进程该会话的 abort_event；带 turn_id 时只置位精确匹配的回合。

    不传 turn_id 是「停止」语义：停当前会话全部活跃回合。传 turn_id 是插话语义：
    迟到的广播只命中发起时的那个回合，绝不误杀刚启动的排队新回合。
    """
    entries = _abort_events.get(session_id)
    if not entries:
        return False
    matched = [entry for entry in entries if turn_id is None or entry.turn_id == turn_id]
    if not matched:
        logger.info(
            "插话中断本地未命中（回合已终结）session_id=%s turn_id=%s", session_id, turn_id
        )
        return False
    for entry in matched:
        entry.event.set()
    return True


def _on_cross_worker_interrupt(name_suffix: str) -> bool:
    """跨 worker hook：从标志名后缀解析会话与可选 turn_id，精确置位本地回合。"""

    session_id, sep, turn_id = name_suffix.partition("|")
    return _fire_local_interrupt(session_id, turn_id if sep else None)


def _register_abort_event(session_id: str, turn_id: str, event: asyncio.Event) -> None:
    _abort_events.setdefault(session_id, set()).add(
        _TurnAbort(turn_id=turn_id, event=event)
    )


def _unregister_abort_event(session_id: str, turn_id: str, event: asyncio.Event) -> None:
    entries = _abort_events.get(session_id)
    if entries is None:
        return
    stale = [e for e in entries if e.turn_id == turn_id and e.event is event]
    for entry in stale:
        entries.discard(entry)
    if not entries:
        _abort_events.pop(session_id, None)


# 跨 worker 广播回调：其他 worker 发来的 chat-interrupt:{sid}[|{turn_id}] 触发本进程置位。
redis_distributed.register_interrupt_hook(_on_cross_worker_interrupt)


def request_abort_local(session_id: str, turn_id: str | None = None) -> bool:
    """仅置位本进程 abort_event，不走插话广播。

    供「停止」复用 ADK 的 abort 通道做即时中断（帧级轮询要等下一帧，
    卡在 LLM/工具在途时延迟数秒）。stop 不标插话，与插话区分由
    turn_control.is_stopped 决定；传 turn_id 时只停精确回合。
    """

    return _fire_local_interrupt(session_id, turn_id)


async def request_interrupt(session_id: str, turn_id: str | None = None) -> bool:
    """请求打断某会话当前回合：本进程立即置位 + 广播给其他 worker。

    传 turn_id 时中断信号携带回合标识：本地 hook 与跨 worker hook 都只置位匹配
    的回合，避免迟到的广播误杀刚启动的排队回合。不传时按会话当前活跃回合解析：
    插话发起方（HTTP 端点 / 补充指令）无需感知 turn_id，信号仍精确约束到发起时
    的那个回合，跨 worker 的迟到广播不会误杀后续回合。
    """

    # 未显式指定时解析当前活跃回合，中断信号带上 turn_id 以约束作用域。
    if turn_id is None:
        active = await chat_stream_bus.active_turn(session_id)
        if active is not None:
            turn_id = active.get("turn_id") or None
    local_hit = request_abort_local(session_id, turn_id)
    flag_suffix = f"{session_id}|{turn_id}" if turn_id else session_id
    try:
        await redis_distributed.set_flag(f"{_INTERRUPT_PREFIX}{flag_suffix}", True)
    except Exception:  # noqa: BLE001 - 广播失败不能影响本地中断
        logger.exception("插话中断广播失败 session_id=%s turn_id=%s", session_id, turn_id)
    logger.info(
        "插话中断请求 session_id=%s turn_id=%s local_hit=%s", session_id, turn_id, local_hit
    )
    return local_hit


async def is_turn_busy(session_id: str) -> bool:
    """单一权威 busy 判定：读 chat_stream_bus 的回合登记，取代前端 submitting 口径。

    active_turn 只在 status=running 时返回登记（finish_turn 会改写 status），
    因此后端入队端点据此判断「回答中」，不再依赖前端状态是否同步。
    """
    return await chat_stream_bus.active_turn(session_id) is not None


def _decorate_terminal_frame(
    event: str, data: dict[str, Any], *, interrupted: bool = False
) -> dict[str, Any]:
    """给异常 error 帧注入 interrupted，供前端区分「插话中断后的异常」与真实失败。

    done 帧的 interrupted 由落库器在 chat_service 收口时写入权威快照，这里不再
    setdefault——否则 stop 合成的 done 会被塞入无意义的 interrupted=False。
    """

    if event != "error":
        return data
    decorated = dict(data)
    decorated.setdefault("interrupted", interrupted)
    return decorated


# 起回合串行锁：finish_turn 与 drain 的 start_turn 在同一进程内顺序衔接，
# 不给 /messages/stream 抢占 busy 空档的机会（跨 worker 由 start_turn 的 Lua 兜底）。
_turn_start_lock = asyncio.Lock()


async def _start_drained_turn(session_id: str, item: Any) -> str:
    """为排队项起回合；失败则把消息原样重新入队，保证不丢。

    返回 turn_id 或空串（失败已重新入队）。不在这里重试：占用回合结束后
    会再次 drain 取走重新入队的消息，避免队列乱序与无限重试风暴。
    """
    try:
        return await _begin_streamed_turn_locked(
            session_id=session_id,
            content=item.content,
            provider=item.provider,
            model=item.model,
            client_message_id=None,
            thinking_enabled=item.thinking_enabled,
            web_search_enabled=item.web_search_enabled,
            attachment_ids=item.attachment_ids,
            locale=None,
            mentions=item.mentions or None,
            owner_uid=item.owner_uid,
            source=item.source,
            message_kind=item.message_kind,
        )
    except Exception as exc:  # noqa: BLE001 - 起回合失败必须重新入队，不能丢消息
        logger.exception(
            "排队消息起回合失败，重新入队 session_id=%s item_id=%s source=%s error=%s",
            session_id,
            item.item_id,
            item.source,
            exc,
        )
        # 原样重新入队（含 source/content）：占用回合结束后会再次 drain 取走，
        # 不在这里重试，避免队列乱序与无限重试风暴。
        await turn_input_queue.enqueue(
            session_id,
            content=item.content,
            provider=item.provider,
            model=item.model,
            thinking_enabled=item.thinking_enabled,
            web_search_enabled=item.web_search_enabled,
            attachment_ids=item.attachment_ids,
            mentions=item.mentions,
            owner_uid=item.owner_uid,
            message_kind=item.message_kind,
            source=item.source,
        )
        return ""


async def _drain_one_queued_turn(session_id: str, finished_turn_id: str = "") -> None:
    """回合结束后原子取下一条队列消息并起新回合；队列空则停。

    - 出队是原子的（Lua）：多 worker 不会重复消费，取不到直接返回；
    - 新回合用 spawn_tracked 起后台任务，其 finally 会再次调用本函数，形成链式直到空；
    - 空正文的脏项跳过继续取（出队已移除本条，循环次数受队列长度约束，不会死循环）；
    - 起回合失败时把消息重新入队（保留 source/content），并记录日志，绝不丢消息；
    - 不在这里重试：占用回合结束后会再次 drain 取走重新入队的消息，避免乱序与风暴。
    """

    while True:
        # 清除刚结束回合携带 turn_id 的中断标志：新回合 turn_id 不同，迟到的
        # 广播只按自己的 turn_id 匹配，不会命中新回合；这里清掉避免本地镜像残留。
        if finished_turn_id:
            try:
                await redis_distributed.set_flag(
                    f"{_INTERRUPT_PREFIX}{session_id}|{finished_turn_id}", False
                )
            except Exception:  # noqa: BLE001 - 清标志失败不阻断消费
                logger.exception("清除插话中断标志失败 session_id=%s", session_id)
        try:
            item = await turn_input_queue.dequeue(session_id)
        except Exception:  # noqa: BLE001 - 出队失败不能拖垮回合收尾
            logger.exception("队列出队失败 session_id=%s", session_id)
            return
        if item is None:
            return

        try:
            remaining = await turn_input_queue.total(session_id)
        except Exception:  # noqa: BLE001 - 统计失败不阻断消费，total 退化为 0
            logger.exception("队列长度统计失败 session_id=%s", session_id)
            remaining = 0
        await notification_bus.publish(
            item.owner_uid,
            kind="queue_changed",
            payload={"session_id": session_id, "action": "dequeued", "total": remaining},
        )

        if not item.content:
            logger.warning(
                "队列项正文为空，跳过起回合 session_id=%s item_id=%s",
                session_id,
                item.item_id,
            )
            continue

        # 起回合与上一回合的 finish_turn 串行由外层 finally 的 _turn_start_lock 保证；
        # 这里不重复加锁，避免自锁。
        turn_id = await _start_drained_turn(session_id, item)
        if turn_id:
            logger.info(
                "队列出队起新回合 session_id=%s item_id=%s turn_id=%s owner_uid=%s source=%s",
                session_id,
                item.item_id,
                turn_id,
                item.owner_uid,
                item.source,
            )
        else:
            logger.warning(
                "排队回合启动失败已重新入队 session_id=%s item_id=%s",
                session_id,
                item.item_id,
            )
        # 起回合成功（链式 drain 交给新回合 finally）或失败重新入队（交给占用回合
        # 结束后的 drain），本次 drain 都到此为止，不内联取下一项。
        return


async def _begin_streamed_turn_locked(
    *,
    session_id: str,
    content: str,
    provider: str | None,
    model: str | None,
    client_message_id: str | None,
    thinking_enabled: bool,
    web_search_enabled: bool,
    attachment_ids: list[str],
    locale: str | None,
    mentions: list[dict[str, Any]] | None,
    owner_uid: int | None = None,
    include_followups: bool = True,
    before_produce: Callable[[AsyncSession], Awaitable[None]] | None = None,
    source: str = "user",
    builtin_tools_override: list[str] | None = None,
    message_kind: str = "message",
) -> str:
    """登记回合 + 启动后台生产，返回 turn_id；调用方须已持有 _turn_start_lock。"""

    # start_turn 原子 check-and-set：并发双提交只有一个能占位成功。
    turn_id = await chat_stream_bus.start_turn(session_id)
    # 回合开始广播：已打开同一会话的其它标签页据此立即 attach 续流，
    # 不必等回合结束的 chat_refetch 才看到输出（发起页自己走 SSE，不重复 attach）。
    # source="queue" 的插话/排队新回合，发起页也没有自己的 SSE 流，同样必须 attach。
    if owner_uid is not None:
        await notification_bus.publish(
            owner_uid,
            kind="turn_started",
            payload={"session_id": session_id, "turn_id": turn_id, "source": source},
        )
    spawn_tracked(
        _produce(
            session_id=session_id,
            turn_id=turn_id,
            content=content,
            provider=provider,
            model=model,
            client_message_id=client_message_id,
            thinking_enabled=thinking_enabled,
            web_search_enabled=web_search_enabled,
            attachment_ids=attachment_ids,
            locale=locale,
            mentions=mentions,
            owner_uid=owner_uid,
            include_followups=include_followups,
            builtin_tools_override=builtin_tools_override,
            message_kind=message_kind,
            before_produce=before_produce,
        )
    )
    return turn_id


async def begin_streamed_turn(
    *,
    session_id: str,
    content: str,
    provider: str | None,
    model: str | None,
    client_message_id: str | None,
    thinking_enabled: bool,
    web_search_enabled: bool,
    attachment_ids: list[str],
    locale: str | None,
    mentions: list[dict[str, Any]] | None,
    owner_uid: int | None = None,
    include_followups: bool = True,
    before_produce: Callable[[AsyncSession], Awaitable[None]] | None = None,
    source: str = "user",
    builtin_tools_override: list[str] | None = None,
    message_kind: str = "message",
) -> str:
    """登记回合 + 启动后台生产，返回 turn_id（HTTP 立即响应）。

    before_produce 在后台独立 session 内、生产开始前执行（如编辑重发的截断+审计），
    让这类前置操作也脱离请求作用域；失败会作为 error 帧发布。

    同一会话只允许一个进行中回合：start_turn 在 Redis 上原子占位，已有活跃回合
    时它抛 ValueError（API 层映射 409）。会话级共享状态（ADK session、消息 seq、
    停止标记）都以 session_id 为键，并发回合会互相踩踏，必须在入口收口。
    """

    # 与上一回合的 finish_turn + drain 串行：不占住空档，排队消息不会被并发 POST 挤掉。
    async with _turn_start_lock:
        return await _begin_streamed_turn_locked(
            session_id=session_id,
            content=content,
            provider=provider,
            model=model,
            client_message_id=client_message_id,
            thinking_enabled=thinking_enabled,
            web_search_enabled=web_search_enabled,
            attachment_ids=attachment_ids,
            locale=locale,
            mentions=mentions,
            owner_uid=owner_uid,
            include_followups=include_followups,
            before_produce=before_produce,
            source=source,
            builtin_tools_override=builtin_tools_override,
            message_kind=message_kind,
        )


async def _produce(
    *,
    session_id: str,
    turn_id: str,
    content: str,
    provider: str | None,
    model: str | None,
    client_message_id: str | None,
    thinking_enabled: bool,
    web_search_enabled: bool,
    attachment_ids: list[str],
    locale: str | None,
    mentions: list[dict[str, Any]] | None,
    owner_uid: int | None = None,
    include_followups: bool = True,
    before_produce: Callable[[AsyncSession], Awaitable[None]] | None = None,
    builtin_tools_override: list[str] | None = None,
    message_kind: str = "message",
) -> None:
    """后台消费 stream_session_message，逐帧 publish；异常也发 error 终态帧。"""

    # 后台任务不继承请求上下文：显式设置 sid 让日志可追溯
    set_session_id(session_id)
    terminal = "finished"
    # 插话真打断：本回合的 abort_event 注册到进程内表，供 request_interrupt / 跨 worker hook 置位
    abort_event = asyncio.Event()
    _register_abort_event(session_id, turn_id, abort_event)
    try:
        # 独立 session：请求作用域的 db 会随 HTTP 响应结束而关闭，后台必须自建。
        async with SessionLocal() as db:
            if before_produce is not None:
                await before_produce(db)
            async for frame in chat_service.stream_session_message(
                db,
                session_id=session_id,
                content=content,
                provider=provider,
                model=model,
                client_message_id=client_message_id,
                thinking_enabled=thinking_enabled,
                web_search_enabled=web_search_enabled,
                attachment_ids=attachment_ids,
                locale=locale,
                mentions=mentions,
                abort_signal=abort_event,
                include_followups=include_followups,
                builtin_tools_override=builtin_tools_override,
                message_kind=message_kind,
            ):
                await chat_stream_bus.publish(
                    turn_id,
                    event=frame.event,
                    data=_decorate_terminal_frame(
                        frame.event, frame.data, interrupted=abort_event.is_set()
                    ),
                )
                if frame.event in ("done", "error"):
                    terminal = frame.event
    except Exception as exc:  # noqa: BLE001 - 生产异常必须发 error 终态，否则订阅者永久挂起
        logger.exception("对话回合后台生产失败 session_id=%s turn_id=%s", session_id, turn_id)
        terminal = "error"
        try:
            await chat_stream_bus.publish(
                turn_id,
                event="error",
                data=_decorate_terminal_frame(
                    "error", {"error": str(exc)}, interrupted=abort_event.is_set()
                ),
            )
        except Exception:  # noqa: BLE001 - 连 Redis 都挂了就只能记日志
            logger.exception("发布错误终态帧失败 session_id=%s", session_id)
    finally:
        _unregister_abort_event(session_id, turn_id, abort_event)
        # finish_turn 放开 busy 与 drain 起下一回合必须原子衔接：全程持锁，
        # /messages/stream 的 begin_streamed_turn 也抢同一把锁，排队消息不会被抢占丢失。
        async with _turn_start_lock:
            await chat_stream_bus.finish_turn(session_id, status=terminal)
            # 回合落库完成：通知该用户所有标签页重拉消息列表（取代 5s 轮询）。
            # 发起标签页自己也在读本回合 SSE，但通知让它及其他标签页都能刷新侧栏/统计。
            await notification_bus.publish(
                owner_uid,
                kind="chat_refetch",
                payload={"reason": "turn_finished", "session_id": session_id, "terminal": terminal},
            )
            logger.info(
                "对话回合后台生产结束 session_id=%s turn_id=%s terminal=%s",
                session_id,
                turn_id,
                terminal,
            )
            # 当前回合结束后，依次消费排队消息：链式起新回合，直到队列空。
            # 放在 chat_refetch 通知之后，保证前端先收到本回合落库信号再处理后续回合。
            await _drain_one_queued_turn(session_id, turn_id)
