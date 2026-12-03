"""SSE 下发帧 id 与落库分段 id 一致性测试。

根因回归：persist 此前丢弃 _buffer_delta 的分段 key（~N），下发帧始终带
无后缀原始 id，导致前端实时按 msg:A 合并、历史 seed 按 msg:A~2 补进 →
轨迹账本重复事件 + 乱序。此处验证下发帧 id 与落库行 id 逐段相等。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.adk_runtime.stream_bridge import SseFrame
from app.config import get_settings
from app.db import create_db_engine
from app.models.chat import ChatMessage, ChatSession
from app.models.observation import ObservationTurn
from app.services.chat.chat_service import AdkFramePersister


def _prefix_frame(frame: SseFrame, prefix: str) -> SseFrame:
    """给帧内 message_id / tool_call_id 加本轮唯一前缀。

    ChatMessage.id 是全局主键，写死 "m1"/"c1" 会在历史数据累积下二次运行撞主键。
    """
    data = dict(frame.data)
    for key in ("message_id", "tool_call_id"):
        if isinstance(data.get(key), str):
            data[key] = prefix + data[key]
    return SseFrame(event=frame.event, data=data)


async def _replay(frames: list[SseFrame], tag: str):
    """回放帧序列，返回 (落库行, persist 后的下发帧列表, id 前缀)。

    工具帧的观测记录走独立 DB 会话；会话/观测/message id 均按 tag + 随机派生，
    保证在共享测试租户的历史数据下反复运行互不干扰。
    """
    engine = create_db_engine(get_settings().database_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    uniq = f"{tag}_{uuid.uuid4().hex[:8]}"
    sid = f"s_seg_{uniq}"
    trace_id = f"trace-seg-{uniq}"
    prefix = f"{uniq}_"
    frames = [_prefix_frame(f, prefix) for f in frames]
    try:
        async with session_factory() as db:
            db.add(ChatSession(
                id=sid, title="分段 id 测试", provider="deepseek",
                model="deepseek-flash", adk_user_id="user-1",
            ))
            db.add(ObservationTurn(
                id=trace_id, session_id=sid, agent_id="agent-1",
                provider="deepseek", model="deepseek-flash", status="running",
            ))
            await db.commit()
        async with session_factory() as db:
            persister = AdkFramePersister(db, sid, trace_id=trace_id)
            out_frames = []
            for frame in frames:
                out_frames.append(await persister.persist(frame))
            rows = list((
                await db.execute(
                    select(ChatMessage)
                    .where(ChatMessage.session_id == sid)
                    .order_by(ChatMessage.seq.asc())
                )
            ).scalars().all())
            return rows, out_frames, prefix
    finally:
        await engine.dispose()


def _delta(mid: str, text: str) -> SseFrame:
    return SseFrame(event="assistant_delta", data={"message_id": mid, "delta": text, "partial": True})


def _think(mid: str, text: str, elapsed_ms: int | None = None) -> SseFrame:
    data = {"message_id": mid, "delta": text, "partial": True}
    if elapsed_ms is not None:
        data["elapsed_ms"] = elapsed_ms
    return SseFrame(event="thinking_delta", data=data)


def _tool_start(cid: str) -> SseFrame:
    return SseFrame(event="tool_start", data={
        "tool_call_id": cid, "name": "query_metric", "status": "pending", "arguments": {},
    })


def _final(mid: str, event: str, elapsed_ms: int) -> SseFrame:
    """段结束帧（delta=""、final=true）：与 stream_bridge 终包去重产物同形状。"""
    return SseFrame(event=event, data={
        "message_id": mid, "delta": "", "partial": False,
        "final": True, "elapsed_ms": elapsed_ms,
    })


def _tool_end(cid: str) -> SseFrame:
    return SseFrame(event="tool_end", data={
        "tool_call_id": cid, "name": "query_metric", "status": "success",
        "duration_ms": 1, "result": {"ok": True}, "error": "",
    })


@pytest.mark.asyncio
async def test_thinking_delta_frame_id_matches_persisted_segment() -> None:
    """同一 thinking base id 跨工具 flush 后落为 t1 / t1~2，下发帧 id 逐段对齐。"""
    frames = [
        _think("t1", "先想"),
        _tool_start("c1"), _tool_end("c1"),
        _think("t1", "后想"),
        SseFrame(event="done", data={}),
    ]
    rows, out, p = await _replay(frames, "think")

    thinking_rows = [r for r in rows if r.kind == "thinking"]
    assert [r.id for r in thinking_rows] == [p + "t1", p + "t1~2"]
    # 两段思考下发帧的 message_id 必须与各自落库行 id 一致
    think_frames = [f for f in out if f.event == "thinking_delta"]
    assert [f.data["message_id"] for f in think_frames] == [p + "t1", p + "t1~2"]


@pytest.mark.asyncio
async def test_assistant_delta_frame_id_matches_persisted_segment() -> None:
    """正文段同样写回分段 key，下发帧 id 与落库行 id 一致。"""
    frames = [
        _delta("m1", "段一"),
        _tool_start("c1"), _tool_end("c1"),
        _delta("m1", "段二"),
        SseFrame(event="done", data={}),
    ]
    rows, out, p = await _replay(frames, "answer")

    msg_rows = [r for r in rows if r.kind == "message"]
    assert [r.id for r in msg_rows] == [p + "m1", p + "m1~2"]
    delta_frames = [f for f in out if f.event == "assistant_delta"]
    assert [f.data["message_id"] for f in delta_frames] == [p + "m1", p + "m1~2"]


@pytest.mark.asyncio
async def test_done_assistant_id_matches_last_persisted_segment() -> None:
    """done 帧 assistant_message.id 对齐最后落库的正文分段 key。"""
    done = SseFrame(event="done", data={
        "assistant_message": {"id": "raw-buf-id", "content": "", "created_at": ""},
        "duration_ms": 100,
    })
    frames = [
        _delta("m1", "段一"),
        _tool_start("c1"), _tool_end("c1"),
        _delta("m1", "段二"),
        done,
    ]
    rows, out, p = await _replay(frames, "done")

    done_out = [f for f in out if f.event == "done"]
    assert len(done_out) == 1
    assert done_out[0].data["assistant_message"]["id"] == p + "m1~2"
    # 该 id 确实存在对应落库行
    assert any(r.id == p + "m1~2" and r.kind == "message" for r in rows)


@pytest.mark.asyncio
async def test_same_segment_deltas_share_one_key() -> None:
    """同一段内连续 delta 必须映射到同一分段 key，气泡不被撕成多条。"""
    frames = [
        _delta("m1", "你"),
        _delta("m1", "好"),
        SseFrame(event="done", data={}),
    ]
    rows, out, p = await _replay(frames, "same")

    msg_rows = [r for r in rows if r.kind == "message"]
    assert [r.id for r in msg_rows] == [p + "m1"]
    assert msg_rows[0].content == "你好"
    delta_frames = [f for f in out if f.event == "assistant_delta"]
    assert [f.data["message_id"] for f in delta_frames] == [p + "m1", p + "m1"]


@pytest.mark.asyncio
async def test_thinking_elapsed_ms_persisted_per_segment() -> None:
    """思考段耗取末帧 elapsed_ms，按分段 key 落库；末帧覆盖，正文统计不受影响。"""
    import json

    from app.services.chat.chat_service import message_to_wire

    frames = [
        _think("t1", "先", 0),
        _think("t1", "想", 120),          # t1 末帧 120
        _tool_start("c1"), _tool_end("c1"),
        _think("t1", "后", 250),          # t1~2 末帧 250
        _delta("m1", "答案"),
        SseFrame(event="done", data={"duration_ms": 500, "usage": {"total_tokens": 5}}),
    ]
    rows, _, p = await _replay(frames, "thinkms")

    by_id = {r.id: r for r in rows}
    assert json.loads(by_id[p + "t1"].stats_json or "{}") == {"thinking_duration_ms": 120}
    assert json.loads(by_id[p + "t1~2"].stats_json or "{}") == {"thinking_duration_ms": 250}
    # 正文段仍只挂回答统计，不含思考 key
    answer_stats = json.loads(by_id[p + "m1"].stats_json or "{}")
    assert answer_stats == {"duration_ms": 500, "total_tokens": 5}
    # wire 原样透传思考耗时
    assert message_to_wire(by_id[p + "t1~2"])["stats"] == {"thinking_duration_ms": 250}


@pytest.mark.asyncio
async def test_thinking_without_elapsed_ms_keeps_null_stats() -> None:
    """帧不带 elapsed_ms（旧客户端/回放）时思考段 stats 保持 NULL，不造假。"""
    frames = [
        _think("t1", "先想"),              # 无 elapsed_ms
        SseFrame(event="done", data={}),
    ]
    rows, _, _p = await _replay(frames, "thinknone")

    t1 = next(r for r in rows if r.kind == "thinking")
    assert t1.stats_json is None


@pytest.mark.asyncio
async def test_thinking_elapsed_ms_zero_is_persisted_not_dropped() -> None:
    """单帧思考段 elapsed_ms=0 是真实值，不能被当假值丢弃。"""
    import json

    frames = [
        _think("t1", "秒回", 0),
        SseFrame(event="done", data={}),
    ]
    rows, _, _p = await _replay(frames, "thinkzero")

    t1 = next(r for r in rows if r.kind == "thinking")
    assert json.loads(t1.stats_json or "{}") == {"thinking_duration_ms": 0}


@pytest.mark.asyncio
async def test_done_frame_carries_authoritative_message_snapshot() -> None:
    """终态帧携带完整权威快照（getMessages 同款 wire），前端据此一次性重建账本。

    根因回归：done 帧此前 content=""/tool_calls=[] 是空壳，前端只能靠逐帧
    delta 累积 + refetch seed 硬拼，导致流式暂态出现重复轮次 / 残留进行中。
    """
    user = SseFrame(event="user_message", data={"message_id": "u1", "content": "查看工时"})
    frames = [
        user,
        _think("t1", "思考中", 2453),
        _tool_start("c1"), _tool_end("c1"),
        _delta("m1", "答案"),
        SseFrame(event="done", data={"duration_ms": 500, "usage": {"total_tokens": 5}}),
    ]
    rows, out, p = await _replay(frames, "snapshot")

    done_frames = [f for f in out if f.event == "done"]
    assert len(done_frames) == 1
    snapshot = done_frames[0].data.get("messages")
    assert isinstance(snapshot, list)
    # 快照与落库行一一对应，顺序一致（seq 升序）
    assert [m["id"] for m in snapshot] == [r.id for r in rows]
    # 每条 wire 形状完整：role/kind/content/stats/created_at
    for wire in snapshot:
        assert {"id", "role", "kind", "content", "stats", "created_at"} <= set(wire)
    # 思考段快照带 thinking_duration_ms，工具卡带终态 result/status
    by_id = {m["id"]: m for m in snapshot}
    assert by_id[p + "t1"]["stats"] == {"thinking_duration_ms": 2453}
    assert by_id["tool-card-" + p + "c1"]["tool_call"]["status"] == "success"
    assert by_id[p + "m1"]["content"] == "答案"


@pytest.mark.asyncio
async def test_error_frame_also_carries_snapshot() -> None:
    """error 终态同样带快照：中断半句也能一次性收口，不留残留进行中。"""
    frames = [
        _delta("m1", "半句"),
        SseFrame(event="error", data={"error": "boom"}),
    ]
    rows, out, _p = await _replay(frames, "errsnap")

    err_frames = [f for f in out if f.event == "error"]
    assert len(err_frames) == 1
    snapshot = err_frames[0].data.get("messages")
    assert isinstance(snapshot, list)
    assert [m["id"] for m in snapshot] == [r.id for r in rows]


@pytest.mark.asyncio
async def test_segment_end_frame_keeps_terminal_stats_and_no_empty_row() -> None:
    """段结束帧不得打断落库：终态统计挂载、思考耗时定格、无空行。

    根因回归：段结束帧（delta=""、final=true）此前触发 _flush_all，清空
    _current_assistant_key 归属指针，done 帧的 duration_ms/token 挂不上任何
    正文行 → 刷新后统计丢失。段结束是纯控制信号，落库统一由 done 收口。
    """
    import json

    frames = [
        _think("t1", "思考中", 719),
        _final("t1", "thinking_delta", 2453),
        _delta("m1", "正文"),
        _final("m1", "assistant_delta", 6000),
        SseFrame(event="done", data={
            "duration_ms": 6000, "usage": {"total_tokens": 42},
        }),
    ]
    rows, out, p = await _replay(frames, "segfinal")

    by_kind = {r.kind: r for r in rows}
    # 无空行：思考段与正文各一条，内容完整
    assert by_kind["thinking"].content == "思考中"
    assert by_kind["message"].content == "正文"
    # 终态统计挂在正文行，思考耗时取段结束帧定格值（非末个 partial）
    assert json.loads(by_kind["message"].stats_json or "{}") == {
        "duration_ms": 6000, "total_tokens": 42,
    }
    assert json.loads(by_kind["thinking"].stats_json or "{}") == {
        "thinking_duration_ms": 2453,
    }
    # 段结束帧回写权威分段 key（此处无重名，即原 id）
    finals = [f for f in out if f.event in ("thinking_delta", "assistant_delta")
              and f.data.get("final") is True]
    assert [f.data["message_id"] for f in finals] == [p + "t1", p + "m1"]


@pytest.mark.asyncio
async def test_segment_end_frame_rewrites_suffixed_segment_key() -> None:
    """重名分段（~2）时，段结束帧回写落库 key 而非原始 base id。"""
    frames = [
        _delta("m1", "第一段"),
        SseFrame(event="tool_start", data={"tool_call_id": "c1", "name": "q", "status": "pending", "arguments": {}}),
        _delta("m1", "第二段"),  # m1 已落库 → _buffer_delta 生成 m1~2
        _final("m1", "assistant_delta", 3000),
        SseFrame(event="done", data={"duration_ms": 3000}),
    ]
    rows, out, p = await _replay(frames, "segsuffix")

    assert {r.id for r in rows if r.kind == "message"} == {p + "m1", p + "m1~2"}
    finals = [f for f in out if f.event == "assistant_delta" and f.data.get("final")]
    assert len(finals) == 1
    assert finals[0].data["message_id"] == p + "m1~2"
