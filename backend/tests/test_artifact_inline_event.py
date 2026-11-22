"""正文图表锚点触发 artifact_inline 事件。

工具产出物先于正文到达并落库；正文流式写到 [[图:关键词]] 时，落库器按标题
匹配产出物并发出内联帧，前端据此就地渲染。全程真库 + 真实暂存区，不 mock。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.adk_runtime.stream_bridge import SseFrame
from app.db import SessionLocal
from app.models.chat import ChatSession
from app.models.observation import ObservationTurn
from app.services.chat.chat_service import AdkFramePersister
from app.tools.code_interpreter import remember_pending


def _tool_start(call_id: str) -> SseFrame:
    return SseFrame(
        event="tool_start",
        data={
            "tool_call_id": call_id,
            "name": "run_python",
            "status": "pending",
            "arguments": {"purpose": "测试图表"},
        },
    )


def _tool_end(call_id: str, result: dict) -> SseFrame:
    return SseFrame(
        event="tool_end",
        data={
            "tool_call_id": call_id,
            "name": "run_python",
            "status": "success",
            "duration_ms": 100,
            "result": result,
            "error": "",
        },
    )


def _delta(message_id: str, text: str, *, partial: bool = True) -> SseFrame:
    return SseFrame(
        event="assistant_delta",
        data={"message_id": message_id, "delta": text, "partial": partial},
    )


def _chart_payload(title: str) -> dict:
    return {
        "kind": "chart",
        "title": title,
        "mime": "application/echarts+json",
        "payload": {"xAxis": {}, "series": []},
    }


async def _persist_and_drain(
    db: AsyncSession,
    session_id: str,
    trace_id: str,
    frames: list[SseFrame],
    call_ids: list[str],
) -> tuple[AdkFramePersister, list[SseFrame]]:
    """回放帧序列，返回 (落库器, 所有补充帧)。产出物走真实暂存区。"""

    for call_id in call_ids:
        remember_pending(call_id, [_chart_payload(f"标题{call_id}")])

    persister = AdkFramePersister(db, session_id, trace_id=trace_id)
    extras: list[SseFrame] = []
    for frame in frames:
        await persister.persist(frame)
        extras.extend(persister.drain_extra_frames())
    return persister, extras


async def _seed_session(db: AsyncSession, session_id: str, trace_id: str) -> None:
    """建真实会话与观测回合行；新增行由 conftest 的 autouse fixture 统一清理。"""

    db.add(
        ChatSession(
            id=session_id,
            title="锚点测试",
            provider="deepseek",
            model="deepseek-flash",
            adk_user_id="user-1",
        )
    )
    db.add(
        ObservationTurn(
            id=trace_id,
            session_id=session_id,
            agent_id="agent-1",
            provider="deepseek",
            model="deepseek-flash",
            status="running",
        )
    )
    await db.commit()


@pytest.mark.asyncio
async def test_anchor_emits_inline_artifact() -> None:
    """正文写到锚点时，命中已落库产出物并发出 artifact_inline。"""

    sid = f"anchor-s1-{uuid.uuid4().hex[:8]}"
    trace = f"trace-{uuid.uuid4().hex[:8]}"
    call_id = f"call-{uuid.uuid4().hex[:8]}"
    async with SessionLocal() as db:
        await _seed_session(db, sid, trace)
        _, extras = await _persist_and_drain(
            db,
            sid,
            trace,
            [
                _tool_start(call_id),
                _tool_end(call_id, {"error": ""}),
                _delta("m1", "先看分布。\n"),
                _delta("m1", f"[[图:标题{call_id}]]\n"),
            ],
            [call_id],
        )
    inlines = [f for f in extras if f.event == "artifact_inline"]
    assert len(inlines) == 1
    data = inlines[0].data
    assert data["message_id"] == "m1"
    assert data["tool_call_id"] == call_id
    assert data["anchor"] == f"标题{call_id}"
    assert data["artifact"]["title"] == f"标题{call_id}"
    assert data["artifact"]["kind"] == "chart"
    assert data["artifact"]["id"]


@pytest.mark.asyncio
async def test_anchor_split_across_deltas() -> None:
    """锚点被 delta 切分时，累积扫描仍能检测到完整锚点。"""

    sid = f"anchor-s2-{uuid.uuid4().hex[:8]}"
    trace = f"trace-{uuid.uuid4().hex[:8]}"
    call_id = f"call-{uuid.uuid4().hex[:8]}"
    split = len(call_id) // 2
    async with SessionLocal() as db:
        await _seed_session(db, sid, trace)
        _, extras = await _persist_and_drain(
            db,
            sid,
            trace,
            [
                _tool_start(call_id),
                _tool_end(call_id, {"error": ""}),
                _delta("m1", f"[[图:标题{call_id[:split]}"),
                _delta("m1", f"{call_id[split:]}]]"),
            ],
            [call_id],
        )
    inlines = [f for f in extras if f.event == "artifact_inline"]
    assert len(inlines) == 1
    assert inlines[0].data["anchor"] == f"标题{call_id}"


@pytest.mark.asyncio
async def test_no_anchor_emits_nothing() -> None:
    """正文没有锚点时不出内联帧，锚点协议外的产出物不强行插正文。"""

    sid = f"anchor-s3-{uuid.uuid4().hex[:8]}"
    trace = f"trace-{uuid.uuid4().hex[:8]}"
    call_id = f"call-{uuid.uuid4().hex[:8]}"
    async with SessionLocal() as db:
        await _seed_session(db, sid, trace)
        _, extras = await _persist_and_drain(
            db,
            sid,
            trace,
            [
                _tool_start(call_id),
                _tool_end(call_id, {"error": ""}),
                _delta("m1", "这是普通正文，没有任何图表标记。"),
            ],
            [call_id],
        )
    assert [f for f in extras if f.event == "artifact_inline"] == []


@pytest.mark.asyncio
async def test_unmatched_anchor_emits_nothing() -> None:
    """锚点关键词与任何产出物标题都不匹配时不出内联帧。"""

    sid = f"anchor-s4-{uuid.uuid4().hex[:8]}"
    trace = f"trace-{uuid.uuid4().hex[:8]}"
    call_id = f"call-{uuid.uuid4().hex[:8]}"
    async with SessionLocal() as db:
        await _seed_session(db, sid, trace)
        _, extras = await _persist_and_drain(
            db,
            sid,
            trace,
            [
                _tool_start(call_id),
                _tool_end(call_id, {"error": ""}),
                _delta("m1", "文字\n[[图:完全不相关的图]]"),
            ],
            [call_id],
        )
    assert [f for f in extras if f.event == "artifact_inline"] == []


@pytest.mark.asyncio
async def test_each_anchor_emits_once_even_on_replay() -> None:
    """ADK 终包回放整段正文时，同一锚点只发一次内联帧。"""

    sid = f"anchor-s5-{uuid.uuid4().hex[:8]}"
    trace = f"trace-{uuid.uuid4().hex[:8]}"
    call_id = f"call-{uuid.uuid4().hex[:8]}"
    async with SessionLocal() as db:
        await _seed_session(db, sid, trace)
        _, extras = await _persist_and_drain(
            db,
            sid,
            trace,
            [
                _tool_start(call_id),
                _tool_end(call_id, {"error": ""}),
                _delta("m1", f"[[图:标题{call_id}]]"),
                # 终包回放：partial=False 的整段文本
                _delta("m1", f"[[图:标题{call_id}]]", partial=False),
            ],
            [call_id],
        )
    inlines = [f for f in extras if f.event == "artifact_inline"]
    assert len(inlines) == 1
