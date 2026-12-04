"""协作核心缺陷回归：stop 跳过起回合、打断半句不覆盖交付物、排队失败重入队、分享令牌租户隔离。

全部走真实 DB / 真实 Redis / 真实执行链函数，不 mock 执行缝、不用假返回值冒充模型。
每个测试造的数据由 conftest 的差集清理夹具在结束后删除。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.db import SessionLocal, bypass_tenant_filter
from app.models.chat import ChatSession
from app.models.collaboration import CollaborationMember
from app.models.share import ShareToken
from app.models.tenant import Tenant
from app.request_context import get_tenant_id, tenant_id_var
from app.services.chat import (
    chat_stream_bus,
    chat_stream_orchestrator,
    share_service,
    turn_input_queue,
)
from app.tools.delegate import (
    _append_result,
    _member_is_active,
    _restore_prev_result,
    _take_pending_instruction,
)
from app.tools.subagent_management import stop_subagent


def _ctx(session_id: str):
    from types import SimpleNamespace

    return SimpleNamespace(session=SimpleNamespace(id=session_id))


async def _make_parent(child_session_id: str | None = None) -> tuple[str, int]:
    """造父会话与一个 running 成员，返回 (parent_sid, member_id)。"""

    parent_sid = str(uuid.uuid4())
    async with SessionLocal() as db:
        db.add(
            ChatSession(
                id=parent_sid,
                title=f"collab-core-{uuid.uuid4().hex[:8]}",
                provider="p",
                model="m",
                agent_id="default",
                adk_user_id="1",
            )
        )
        if child_session_id:
            db.add(
                ChatSession(
                    id=child_session_id,
                    title="子代理 · 取证",
                    provider="p",
                    model="m",
                    agent_id="default",
                    adk_user_id="1",
                )
            )
        await db.flush()
        member = CollaborationMember(
            parent_session_id=parent_sid,
            member_session_id=child_session_id,
            role="取证",
            task="查证",
            dispatch_id=uuid.uuid4().hex,
            status="running",
        )
        db.add(member)
        await db.flush()
        member_id = member.id
        await db.commit()
    return parent_sid, member_id


@pytest.mark.asyncio
async def test_stopped_member_is_skipped_before_starting_turn() -> None:
    """stop 后成员状态为 stopped，执行层起回合前的权威校验拒绝启动。

    真实链路：真实工具 stop_subagent 写状态 → 执行层 _member_is_active 读回权威状态。
    断言 stopped 时不放行，且没有新回合登记被创建；running 对照仍放行。
    """

    child_sid = str(uuid.uuid4())
    parent_sid, member_id = await _make_parent(child_session_id=child_sid)

    # 对照：running 时执行层放行
    assert await _member_is_active(
        member_id,
        parent_session_id=parent_sid,
        role="取证",
        owner_user_id=None,
        phase="对照",
    ) is True

    # 真实停止工具：把成员停成 stopped（子会话无活跃回合，stop_session 如实返回 False，
    # 但成员状态必须被写成 stopped）
    outcome = await stop_subagent(all=True, tool_context=_ctx(parent_sid))
    assert outcome["status"] == "ok"
    assert any(m["role"] == "取证" for m in outcome["stopped"])

    async with SessionLocal() as db:
        row = await db.get(CollaborationMember, member_id)
        assert row is not None and row.status == "stopped"

    # 执行层权威校验：停止后拒绝起新回合
    assert await _member_is_active(
        member_id,
        parent_session_id=parent_sid,
        role="取证",
        owner_user_id=None,
        phase="起首个回合",
    ) is False
    # 没有任何回合登记被执行层创建
    assert await chat_stream_bus.active_turn(child_sid) is None
    # 待执行补充指令一并清空，不会被重新拉起
    assert await _take_pending_instruction(member_id) == ""


@pytest.mark.asyncio
async def test_interrupted_done_half_sentence_does_not_override_full_deliverable() -> None:
    """补充指令打断的 done 半句不得覆盖上一轮完整交付物。

    真实执行链：完整交付物先落库 → 新回合增量半句追加 → 被打断时执行层调用
    _restore_prev_result 还原上一轮结论。断言最终保留完整交付物、不含半句。
    """

    parent_sid, member_id = await _make_parent()
    full_deliverable = "【结论】上一轮完整交付物，含结论、发现、已验证、未覆盖四段。" * 3

    await _append_result(member_id, full_deliverable)
    async with SessionLocal() as db:
        assert (await db.get(CollaborationMember, member_id)).result == full_deliverable

    # 被补充指令打断的回合：增量半句先落库（边跑边落），done 帧带 interrupted=True。
    half_sentence = "（被打断的半句…）"
    await _append_result(member_id, half_sentence)
    async with SessionLocal() as db:
        polluted = (await db.get(CollaborationMember, member_id)).result
    assert polluted == full_deliverable + half_sentence

    # 执行层判定为「打断而非完成」：还原上一轮结论，不采纳 done 正文。
    await _restore_prev_result(member_id, full_deliverable)
    async with SessionLocal() as db:
        final = (await db.get(CollaborationMember, member_id)).result
    assert final == full_deliverable
    assert half_sentence not in final


@pytest.mark.asyncio
async def test_queued_turn_start_failure_requeues_without_loss() -> None:
    """排队消息起回合失败时重新入队不丢，且保住正文与 source。

    真实链路：真实 turn_input_queue 入队 → 真实 chat_stream_bus 登记活跃回合制造占用 →
    真实 _drain_one_queued_turn 起回合失败（ValueError）→ 内部重新入队。
    断言起回合失败后消息原样重新入队、内容与来源不变，且不会在队列里丢失。
    """

    sid = f"queue-requeue-{uuid.uuid4().hex[:10]}"
    content = "排队消息：失败也要保住我"
    await turn_input_queue.enqueue(
        sid,
        content=content,
        provider="p",
        model="m",
        thinking_enabled=False,
        web_search_enabled=False,
        attachment_ids=[],
        mentions=[],
        owner_uid=None,
        source="collab_summary",
    )
    assert len(await turn_input_queue.list_items(sid)) == 1

    # 真实占用回合登记：begin_streamed_turn 的 start_turn 会抛「已有进行中的回合」。
    turn_id = await chat_stream_bus.start_turn(sid)
    assert turn_id
    try:
        assert await chat_stream_bus.active_turn(sid) is not None
        await chat_stream_orchestrator._drain_one_queued_turn(sid)

        # 失败后消息已原样重新入队（不丢、不改来源）
        items = await turn_input_queue.list_items(sid)
        assert len(items) == 1, "起回合失败后消息必须重新入队，不能丢"
        assert items[0].content == content
        assert items[0].source == "collab_summary"
    finally:
        await chat_stream_bus.finish_turn(sid)
        # 清空队列，避免污染后续测试
        while await turn_input_queue.dequeue(sid) is not None:
            pass


@pytest.mark.asyncio
async def test_share_resolve_scopes_to_token_owner_tenant() -> None:
    """共享令牌解析只访问所属租户数据，跨租户读不到会话。

    真实链路：真实建租户 → 在 A 租户建会话与分享 → 切到 B 租户上下文解析同一令牌 →
    resolve_share 内部 bypass 查 token + 反查会话租户 + 显式 set_tenant_id。
    断言返回 A 租户 id、上下文切到 A，B 上下文下读不到 A 的会话。
    """

    suffix = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        with bypass_tenant_filter():
            tenant_a = Tenant(name=f"share-A-{suffix}", slug=f"share_a_{suffix}", status="active")
            tenant_b = Tenant(name=f"share-B-{suffix}", slug=f"share_b_{suffix}", status="active")
            db.add_all([tenant_a, tenant_b])
            await db.flush()
            tid_a, tid_b = tenant_a.id, tenant_b.id
        await db.commit()

    session_id = f"share-{suffix}"
    token_a = tenant_id_var.set(tid_a)
    try:
        async with SessionLocal() as db:
            db.add(
                ChatSession(
                    id=session_id,
                    title="A 的分享会话",
                    provider="p",
                    model="m",
                    adk_user_id="u",
                )
            )
            await db.commit()
            raw, row = await share_service.create_share(
                db, session_id=session_id, created_by=1, expires_in_hours=24
            )
            assert row.tenant_id == tid_a
    finally:
        tenant_id_var.reset(token_a)

    # 切到 B 租户上下文解析 A 的令牌
    token_b = tenant_id_var.set(tid_b)
    try:
        async with SessionLocal() as db:
            # B 上下文下用 ORM 读不到 A 的会话（租户过滤生效）
            assert await db.get(ChatSession, session_id) is None

            resolved_sid, resolved_tid = await share_service.resolve_share(db, raw)
            assert resolved_sid == session_id
            assert resolved_tid == tid_a
            # resolve 后上下文已切到令牌所属租户，只能读到 A 的数据
            assert get_tenant_id() == tid_a
            assert await db.get(ChatSession, session_id) is not None

            # 显式切回 B：仍读不到 A 的会话
            token_back = tenant_id_var.set(tid_b)
            try:
                assert await db.get(ChatSession, session_id) is None
            finally:
                tenant_id_var.reset(token_back)
    finally:
        # 回到 conftest 夹具设定的测试租户上下文，避免污染后续测试。
        # resolve_share 内部会 set 到令牌所属租户，这里用 token reset 恢复栈。
        tenant_id_var.reset(token_b)

    # 顺带核对分享令牌确实落在 A 租户（bypass 读权威行）
    from app.services.platform.auth_service import hash_token

    async with SessionLocal() as db:
        with bypass_tenant_filter():
            stored = await db.scalar(
                select(ShareToken).where(ShareToken.token_hash == hash_token(raw))
            )
            assert stored is not None
            assert stored.tenant_id == tid_a
