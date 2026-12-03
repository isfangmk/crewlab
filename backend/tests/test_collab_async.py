"""协作成员异步编排的核心语义：终止态粘性、状态/结果查询、停止无活跃成员、
补充指令的投递与竞态收口。

真 DB（conftest 自动清理新增行），不 mock；不依赖 LLM。
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from app.db import SessionLocal
from app.models.chat import ChatSession
from app.models.collaboration import CollaborationMember
from app.tools.delegate import (
    _finish_member_if_idle,
    _set_member_final,
    _take_pending_instruction,
    _wire,
)
from app.tools.subagent_management import (
    get_subagent_result,
    get_subagent_status,
    send_subagent_instruction,
    stop_subagent,
)


def _ctx(session_id: str) -> SimpleNamespace:
    return SimpleNamespace(session=SimpleNamespace(id=session_id))


async def _make_parent_with_member(*, dispatch_id: str, status: str = "running") -> tuple[str, int]:
    async with SessionLocal() as db:
        session = ChatSession(
            id=str(uuid.uuid4()),
            title="collab-async-test",
            provider="p",
            model="m",
            agent_id="default",
            adk_user_id="1",
        )
        db.add(session)
        await db.commit()
        member = CollaborationMember(
            parent_session_id=session.id,
            role="指标取证",
            task="查指标",
            dispatch_id=dispatch_id,
            status=status,
            result="已有结论",
        )
        db.add(member)
        await db.commit()
        await db.refresh(member)
        return session.id, member.id


@pytest.mark.asyncio
async def test_stopped_is_sticky_against_late_done() -> None:
    """停止后子回合收口的 done 不得把状态覆盖回 done（保持停止语义）。"""
    parent_sid, member_id = await _make_parent_with_member(dispatch_id=uuid.uuid4().hex)

    await _set_member_final(member_id, status="stopped", stop_reason="model")
    await _set_member_final(member_id, status="done")

    async with SessionLocal() as db:
        row = await db.get(CollaborationMember, member_id)
        assert row is not None
        assert row.status == "stopped"
        assert row.stop_reason == "model"
        assert row.result == "已有结论"  # 停止前的部分结论保留


@pytest.mark.asyncio
async def test_status_and_result_tools_read_authoritative_rows() -> None:
    parent_sid, member_id = await _make_parent_with_member(dispatch_id=uuid.uuid4().hex)
    ctx = _ctx(parent_sid)

    status = await get_subagent_status(tool_context=ctx)
    assert status["total"] == 1
    assert status["running"] == 1
    assert status["members"][0]["role"] == "指标取证"

    result = await get_subagent_result(role="指标取证", tool_context=ctx)
    assert result["result"] == "已有结论"
    assert result["member_status"] == "running"

    # _wire 必须带全异步编排字段，前端/工具都据此判断
    async with SessionLocal() as db:
        row = await db.get(CollaborationMember, member_id)
        assert row is not None
        wire = _wire(row)
    for key in ("result", "error", "stop_reason", "dispatch_id", "status"):
        assert key in wire


@pytest.mark.asyncio
async def test_stop_without_running_members_is_noop() -> None:
    dispatch_id = uuid.uuid4().hex
    parent_sid, member_id = await _make_parent_with_member(dispatch_id=dispatch_id, status="done")
    outcome = await stop_subagent(all=True, tool_context=_ctx(parent_sid))
    assert outcome["status"] == "ok"
    assert outcome["stopped"] == []
    async with SessionLocal() as db:
        row = await db.get(CollaborationMember, member_id)
        assert row is not None and row.status == "done"


@pytest.mark.asyncio
async def test_supplement_instruction_is_recorded_and_taken_once() -> None:
    """补充指令挂到成员行上，取用一次即清空（不重复执行）。"""

    parent_sid, member_id = await _make_parent_with_member(dispatch_id=uuid.uuid4().hex)
    ctx = _ctx(parent_sid)

    outcome = await send_subagent_instruction(
        instruction="顺便把最近一小时的日志也看了",
        role="指标取证",
        tool_context=ctx,
    )
    # 子会话还没建时无法打断，但指令已落库，成员协程取得到。
    assert outcome["status"] == "sent"
    async with SessionLocal() as db:
        row = await db.get(CollaborationMember, member_id)
        assert row is not None
        assert row.pending_instruction == "顺便把最近一小时的日志也看了"

    assert await _take_pending_instruction(member_id) == "顺便把最近一小时的日志也看了"
    assert await _take_pending_instruction(member_id) == ""


@pytest.mark.asyncio
async def test_supplement_instruction_rejected_after_member_finished() -> None:
    """成员已结束就不要再接受补充指令（否则会被重新拉起）。"""

    parent_sid, member_id = await _make_parent_with_member(
        dispatch_id=uuid.uuid4().hex, status="done"
    )
    outcome = await send_subagent_instruction(
        instruction="再查一次",
        role="指标取证",
        tool_context=_ctx(parent_sid),
    )
    assert outcome["status"] == "not_running"
    async with SessionLocal() as db:
        row = await db.get(CollaborationMember, member_id)
        assert row is not None and row.pending_instruction is None


@pytest.mark.asyncio
async def test_finish_member_if_idle_defers_when_instruction_pending() -> None:
    """收口与投递互斥：指令已落库时不收口，避免补充指令被丢掉。"""

    parent_sid, member_id = await _make_parent_with_member(dispatch_id=uuid.uuid4().hex)
    await send_subagent_instruction(
        instruction="换个口径再查",
        role="指标取证",
        tool_context=_ctx(parent_sid),
    )

    # 有待执行指令 → 不收口
    assert await _finish_member_if_idle(member_id) is False
    async with SessionLocal() as db:
        row = await db.get(CollaborationMember, member_id)
        assert row is not None and row.status == "running"

    # 取走指令后 → 可收口
    await _take_pending_instruction(member_id)
    assert await _finish_member_if_idle(member_id) is True
    async with SessionLocal() as db:
        row = await db.get(CollaborationMember, member_id)
        assert row is not None and row.status == "done"


@pytest.mark.asyncio
async def test_stop_subagent_does_not_overwrite_completed_member() -> None:
    """停止不能覆盖已完成成员的状态（TOCTOU）。

    目标列表是停止前的快照；窗口内成员完成（done）后，停止的无条件写会把
    done 改成 stopped——交付物还在，但状态错了。
    """

    parent_sid, member_id = await _make_parent_with_member(
        dispatch_id=uuid.uuid4().hex, status="running"
    )
    # 模拟窗口：成员先完成
    await _finish_member_if_idle(member_id)

    outcome = await stop_subagent(all=True, tool_context=_ctx(parent_sid))
    assert outcome["stopped"] == []
    async with SessionLocal() as db:
        row = await db.get(CollaborationMember, member_id)
        assert row is not None and row.status == "done"


@pytest.mark.asyncio
async def test_final_answer_uses_only_current_turn_messages() -> None:
    """交付物只取本回合的正文，不能捞到上一轮的旧交付物。

    done 帧的 messages 是子会话全部历史。补充指令回合产出短答复时，
    往前找会拿到上一轮的长交付物，把新产出覆盖掉。
    """

    from app.tools.delegate import _final_answer_from_done

    data = {
        "messages": [
            {"role": "user", "kind": "message", "content": "派发指令"},
            {"role": "assistant", "kind": "message", "content": "上一轮的完整交付物，" * 20},
            {"role": "user", "kind": "message", "content": "【补充指令】补一条"},
            {"role": "assistant", "kind": "message", "content": "补的一条：新的结论"},
        ]
    }
    result = await _final_answer_from_done(data)
    assert "上一轮" not in result
    assert "补的一条" in result


@pytest.mark.asyncio
async def test_final_answer_joins_multiple_bubbles_of_current_turn() -> None:
    """一个回合可能有多个 assistant 气泡（工具调用会切气泡），要拼起来。

    只取最后一个气泡会丢掉前面气泡里的结论与证据。
    """

    from app.tools.delegate import _final_answer_from_done

    data = {
        "messages": [
            {"role": "user", "kind": "message", "content": "派发指令"},
            {"role": "assistant", "kind": "message", "content": "【结论】结论在这里"},
            {"role": "assistant", "kind": "message", "content": "【已验证】证据在这里"},
        ]
    }
    result = await _final_answer_from_done(data)
    assert "【结论】结论在这里" in result
    assert "【已验证】证据在这里" in result

