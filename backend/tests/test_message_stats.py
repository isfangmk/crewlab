"""回答统计（耗时 / token）与建议问题指令闸门。

stats_json 只在运行结束（done）时挂到最后一条 assistant 气泡；
无统计保持 NULL——禁止假 0。建议问题块只在与用户直接对话的根 Agent 上启用。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.adk_runtime.agent_factory import FOLLOWUPS_INSTRUCTION, build_chat_agent
from app.adk_runtime.stream_bridge import SseFrame
from app.models.chat import ChatMessage, ChatSession
from app.models.observation import ObservationTurn
from app.services.chat.chat_service import AdkFramePersister, message_to_wire
from tests.conftest import with_isolated_tenant


async def _persist_frames(frames: list[SseFrame], ids: dict[str, str]) -> list[ChatMessage]:
    """真 PG 上回放帧序列，返回落库消息行；调用方用独立租户隔离存量数据。"""

    sid = ids["sid"]
    trace_id = ids["trace_id"]
    async def body(db) -> list[ChatMessage]:
        db.add(
            ChatSession(
                id=sid,
                title="统计测试",
                provider="deepseek",
                model="deepseek-flash",
                adk_user_id="user-1",
            )
        )
        # 工具帧要挂观测记录：真实链路 start_chat_turn 先建 turn，这里同款预置
        db.add(
            ObservationTurn(
                id=trace_id,
                session_id=sid,
                agent_id="agent-1",
                provider="deepseek",
                model="deepseek-flash",
                status="running",
            )
        )
        await db.commit()
        persister = AdkFramePersister(db, sid, trace_id=trace_id)
        for frame in frames:
            await persister.persist(frame)
        rows = (
            (
                await db.execute(
                    select(ChatMessage)
                    .where(ChatMessage.session_id == sid)
                    .order_by(ChatMessage.seq.asc())
                )
            )
            .scalars()
            .all()
        )
        return list(rows)

    return await with_isolated_tenant(body)


def _ids(*names: str) -> dict[str, str]:
    """为本次用例生成唯一 session / trace / 消息 id，避免共享库主键冲突。"""

    out = {"sid": f"s-stats-{uuid.uuid4().hex[:8]}", "trace_id": f"tr-{uuid.uuid4().hex[:8]}"}
    for name in names:
        out[name] = f"{name}-{uuid.uuid4().hex[:8]}"
    return out


def _delta(message_id: str, text: str) -> SseFrame:
    return SseFrame(
        event="assistant_delta",
        data={"message_id": message_id, "delta": text, "partial": False},
    )


@pytest.mark.asyncio
async def test_done_stats_land_on_last_assistant_bubble() -> None:
    """done 帧的耗时 / token 只挂到本运行最后一条气泡；前面的气泡无统计。"""

    done = SseFrame(
        event="done",
        data={
            "usage": {"prompt_tokens": 900, "completion_tokens": 334, "total_tokens": 1234},
            "duration_ms": 3210,
        },
    )
    ids = _ids("m1", "m2")
    rows = await _persist_frames(
        [_delta(ids["m1"], "第一段"), _delta(ids["m2"], "第二段"), done], ids
    )
    assert [r.id for r in rows] == [ids["m1"], ids["m2"]]
    assert rows[0].stats_json is None
    assert json.loads(rows[1].stats_json or "{}") == {
        "duration_ms": 3210,
        "prompt_tokens": 900,
        "completion_tokens": 334,
        "total_tokens": 1234,
    }


@pytest.mark.asyncio
async def test_done_without_stats_keeps_null() -> None:
    """停止路径的 done 没有 usage / duration：保持 NULL，不造假 0。"""

    ids = _ids("m1")
    rows = await _persist_frames(
        [_delta(ids["m1"], "你好"), SseFrame(event="done", data={})], ids
    )
    assert rows[0].stats_json is None


@pytest.mark.asyncio
async def test_partial_usage_only_keeps_known_keys() -> None:
    """只有部分键时只落已知键（例如拿不到 prompt_tokens 时不补 0）。"""

    done = SseFrame(
        event="done",
        data={"usage": {"total_tokens": 500}, "duration_ms": 800},
    )
    ids = _ids("m1")
    rows = await _persist_frames([_delta(ids["m1"], "好"), done], ids)
    assert json.loads(rows[0].stats_json or "{}") == {
        "duration_ms": 800,
        "total_tokens": 500,
    }


def test_message_to_wire_exposes_stats() -> None:
    now = datetime.now(timezone.utc)
    with_stats = ChatMessage(
        id="m1",
        session_id="session-1",
        role="assistant",
        kind="message",
        content="你好",
        stats_json=json.dumps({"duration_ms": 10, "total_tokens": 5}),
        seq=1,
        created_at=now,
    )
    without_stats = ChatMessage(
        id="m2",
        session_id="session-1",
        role="assistant",
        kind="message",
        content="好",
        seq=2,
        created_at=now,
    )
    assert message_to_wire(with_stats)["stats"] == {"duration_ms": 10, "total_tokens": 5}
    assert message_to_wire(without_stats)["stats"] is None


def test_message_to_wire_exposes_interrupted() -> None:
    """插话打断标记必须下发到 wire，前端才能标注「已打断」；非打断为 False。"""

    now = datetime.now(timezone.utc)
    interrupted = ChatMessage(
        id="m-int",
        session_id="session-1",
        role="assistant",
        kind="message",
        content="被打断的半句",
        interrupted=True,
        seq=1,
        created_at=now,
    )
    normal = ChatMessage(
        id="m-norm",
        session_id="session-1",
        role="assistant",
        kind="message",
        content="完整回复",
        seq=2,
        created_at=now,
    )
    assert message_to_wire(interrupted)["interrupted"] is True
    assert message_to_wire(normal)["interrupted"] is False


def _think(message_id: str, text: str) -> SseFrame:
    return SseFrame(
        event="thinking_delta",
        data={"message_id": message_id, "delta": text, "partial": False},
    )


@pytest.mark.asyncio
async def test_thinking_segments_persist_in_arrival_order() -> None:
    """思考段落库 kind=thinking，与正文按到达顺序成行；统计只挂正文气泡。"""

    done = SseFrame(
        event="done",
        data={"usage": {"total_tokens": 10}, "duration_ms": 100},
    )
    ids = _ids("t1", "m1")
    rows = await _persist_frames(
        [_think(ids["t1"], "先想"), _think(ids["t1"], "一想"), _delta(ids["m1"], "答案"), done],
        ids,
    )
    assert [(r.id, r.kind, r.content) for r in rows] == [
        (ids["t1"], "thinking", "先想一想"),
        (ids["m1"], "message", "答案"),
    ]
    assert rows[0].stats_json is None
    assert json.loads(rows[1].stats_json or "{}")["total_tokens"] == 10


@pytest.mark.asyncio
async def test_thinking_flushes_before_tool_card() -> None:
    """工具边界先落思考段：思考不能插到工具卡后面去。"""

    async def body(db) -> None:
        sid = f"s_think_{uuid.uuid4().hex[:8]}"
        trace_id = f"tr-think-{uuid.uuid4().hex[:8]}"
        t1 = f"t1-{uuid.uuid4().hex[:8]}"
        m1 = f"m1-{uuid.uuid4().hex[:8]}"
        db.add(
            ChatSession(
                id=sid,
                title="思考边界测试",
                provider="deepseek",
                model="deepseek-flash",
                adk_user_id="user-1",
            )
        )
        db.add(
            ObservationTurn(
                id=trace_id,
                session_id=sid,
                agent_id="agent-1",
                provider="deepseek",
                model="deepseek-flash",
                status="running",
            )
        )
        await db.commit()
        persister = AdkFramePersister(db, sid, trace_id=trace_id)
        for frame in [
            _think(t1, "调工具前想的"),
            SseFrame(
                event="tool_start",
                data={
                    "tool_call_id": "c1",
                    "name": "query_metric",
                    "status": "pending",
                    "arguments": {"q": "cpu"},
                },
            ),
            SseFrame(
                event="tool_end",
                data={
                    "tool_call_id": "c1",
                    "name": "query_metric",
                    "status": "success",
                    "duration_ms": 12,
                    "result": {"ok": True},
                    "error": "",
                },
            ),
            _delta(m1, "结论"),
            SseFrame(event="done", data={}),
        ]:
            await persister.persist(frame)
        rows = list(
            (
                await db.execute(
                    select(ChatMessage)
                    .where(ChatMessage.session_id == sid)
                    .order_by(ChatMessage.seq.asc())
                )
            )
            .scalars()
            .all()
        )
        assert [r.kind for r in rows] == ["thinking", "tool_card", "message"]
        assert rows[0].content == "调工具前想的"
        assert rows[2].content == "结论"

    await with_isolated_tenant(body)


def test_message_to_wire_passes_thinking_kind() -> None:
    now = datetime.now(timezone.utc)
    row = ChatMessage(
        id="t1",
        session_id="session-1",
        role="assistant",
        kind="thinking",
        content="想",
        seq=1,
        created_at=now,
    )
    wire = message_to_wire(row)
    assert wire["kind"] == "thinking"
    assert wire["role"] == "assistant"


def test_followups_instruction_gating() -> None:
    """建议问题块只装配进与用户直接对话的根 Agent。"""

    common = dict(
        provider_id="deepseek",
        model="deepseek-flash",
        base_url="https://api.example.com/v1",
        api_key="test-key",
        agent_name="demo",
        agent_description="演示",
        persona_instruction="",
        thinking_enabled=False,
        skills=[],
    )
    root = build_chat_agent(include_followups=True, **common)
    assert "```suggestions" in root.instruction
    assert FOLLOWUPS_INSTRUCTION in root.instruction
    # 建议问题必须以用户口吻出题、禁止模型口吻，防风格回退
    assert "用户自己的口吻" in FOLLOWUPS_INSTRUCTION
    assert "禁止用助理/模型的口吻" in FOLLOWUPS_INSTRUCTION

    no_followups = build_chat_agent(include_followups=False, **common)
    assert "```suggestions" not in no_followups.instruction
