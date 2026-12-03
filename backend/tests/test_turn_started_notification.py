"""回合开始广播 turn_started：其它标签据此立即 attach 续流。

根因回归：此前回合开始只在 Redis 登记，不通知同会话其它标签；它们只能等回合
结束的 chat_refetch 才看到输出（"等结束了才出来"）。这里只把后台生产替换成
立即收口（避免慢），通知机制本身走 notification_bus/Redis。
"""

from __future__ import annotations

import asyncio
import uuid

from sqlalchemy import select

from app.db import SessionLocal
from app.models.chat import ChatSession
from app.services.chat import chat_stream_orchestrator
from app.services.platform import notification_bus

_TURN_START_UID = 990025


async def test_begin_streamed_turn_broadcasts_turn_started(monkeypatch) -> None:
    """登记回合后广播 turn_started，带 session_id/turn_id，供别标签 attach。"""

    sid = str(uuid.uuid4())
    seen_turn_ids: list[str] = []

    async def fake_produce(**kwargs) -> None:  # 只验证通知，不跑完整回合
        seen_turn_ids.append(kwargs["turn_id"])

    # 后台生产替换为立即结束；通知/登记/帧总线仍是原实现。
    monkeypatch.setattr(chat_stream_orchestrator, "_produce", fake_produce)

    from sqlalchemy import delete

    async with SessionLocal() as db:
        db.add(
            ChatSession(
                id=sid,
                title="回合开始广播测试",
                provider="test",
                model="test",
                agent_id="default",
                adk_user_id="turn-start-user",
                owner_user_id=_TURN_START_UID,
            )
        )
        await db.commit()

    try:
        turn_id = await chat_stream_orchestrator.begin_streamed_turn(
            session_id=sid,
            content="你好",
            provider=None,
            model=None,
            client_message_id=None,
            thinking_enabled=False,
            web_search_enabled=False,
            attachment_ids=[],
            locale=None,
            mentions=None,
            owner_uid=_TURN_START_UID,
        )

        payloads: list[dict] = []
        async for _sid, kind, payload in notification_bus.subscribe(_TURN_START_UID, last_id="0-0"):
            if kind == "turn_started" and payload.get("session_id") == sid:
                payloads.append(payload)
                break

        assert payloads, "未收到 turn_started 通知"
        assert payloads[0].get("turn_id") == turn_id
        # turn_started 在 begin_streamed_turn 内 await 发布，返回即已发出；
        # 这里只等后台被调度起来，用轮询而非固定 sleep。
        deadline = asyncio.get_running_loop().time() + 2
        while not seen_turn_ids and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.01)
        assert seen_turn_ids, "后台生产未被触发"
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ChatSession).where(ChatSession.id == sid))
            await db.commit()
