"""回归：连续派发多批子任务时，每一批的交付物都要汇总，不能只汇总最后一批。

先复现缺陷：_maybe_trigger_summary 只认「最近一个 dispatch_id」，
第一批先完成时会被判为旧批次而永久跳过汇总。

不依赖 LLM（用 _maybe_trigger_summary 的判定逻辑做纯函数级验证）。
"""

from __future__ import annotations

import uuid

import pytest

from app.db import SessionLocal
from app.models.chat import ChatSession
from app.models.collaboration import CollaborationMember


@pytest.mark.asyncio
async def test_two_dispatch_batches_each_get_summarized() -> None:
    """两批先后派发，先完成的第一批也要有自己的汇总。"""

    async with SessionLocal() as db:
        sid = str(uuid.uuid4())
        # 批次 id 派生随机前缀：汇总完成标记按 dispatch_id 全局存 Redis，
        # 固定值会跨运行命中上一次的 done 标记导致本批被误判已汇总。
        d1, d2 = f"D1-{uuid.uuid4().hex[:8]}", f"D2-{uuid.uuid4().hex[:8]}"
        db.add(
            ChatSession(
                id=sid,
                title="collab-batch-test",
                provider="p",
                model="m",
                agent_id="default",
                adk_user_id="1",
            )
        )
        await db.commit()
        # 第一批先派、已完成；第二批后派、仍在跑。
        for role in ("A1", "A2"):
            db.add(
                CollaborationMember(
                    parent_session_id=sid,
                    role=role,
                    task="第一批",
                    dispatch_id=d1,
                    status="done",
                    result="第一批结论",
                )
            )
        db.add(
            CollaborationMember(
                parent_session_id=sid,
                role="B1",
                task="第二批",
                dispatch_id=d2,
                status="running",
            )
        )
        await db.commit()

    from app.tools.delegate import _pending_summary_batches

    pending = await _pending_summary_batches(sid)
    assert pending == [d1], (
        "第一批已全部终态，应当有自己的汇总；只认最后一批会丢掉第一批的交付物"
    )


@pytest.mark.asyncio
async def test_claim_flag_is_one_shot() -> None:
    """跨 worker 一次性领取：同一标记只能被抢到一次。

    汇总去重依赖它——进程内集合在多 worker 下无效（两个 worker 会各汇总一次）。
    """

    from app.services.platform import redis_distributed

    name = f"collab-summary-test-{uuid.uuid4().hex}"
    assert await redis_distributed.claim_flag(name) is True
    assert await redis_distributed.claim_flag(name) is False


@pytest.mark.asyncio
async def test_delete_parent_session_removes_child_agent_sessions() -> None:
    """删除父会话要连带删掉子代理会话。

    成员行随父会话 CASCADE 消失，但子会话是独立行：不删会变成用户可见的孤儿
    （「子代理 · 角色」留在会话列表里），后台回合还在跑、白烧 token。
    """

    from app.services.chat import chat_service

    async with SessionLocal() as db:
        parent_id = str(uuid.uuid4())
        child_id = str(uuid.uuid4())
        db.add(
            ChatSession(
                id=parent_id,
                title="collab-delete-test",
                provider="p",
                model="m",
                agent_id="default",
                adk_user_id="1",
            )
        )
        db.add(
            ChatSession(
                id=child_id,
                title="子代理 · 甲",
                provider="p",
                model="m",
                agent_id="default",
                adk_user_id="1",
            )
        )
        await db.commit()
        db.add(
            CollaborationMember(
                parent_session_id=parent_id,
                member_session_id=child_id,
                role="甲",
                task="t",
                dispatch_id="D1",
                status="running",
            )
        )
        await db.commit()

        await chat_service.delete_session(db, parent_id)

    async with SessionLocal() as db:
        assert await db.get(ChatSession, parent_id) is None
        assert await db.get(ChatSession, child_id) is None, "子代理会话应随父会话删除"
