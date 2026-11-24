"""回答引用来源：抽取口径（纯函数）与落库收口（真实库回放）。

来源由落库器在 tool_end 累积、done 时写最后一条正文行；
前端只读该字段，不跨消息猜数据关系。测试结束清理专属数据。
"""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.adk_runtime.stream_bridge import SseFrame
from app.config import get_settings
from app.db import create_db_engine
from app.models.chat import ChatMessage, ChatSession
from app.models.observation import ObservationTurn
from app.services.chat.chat_service import AdkFramePersister, message_to_wire
from app.services.chat.message_sources import collect_sources, extract_sources


def test_extract_knowledge_sources() -> None:
    items = extract_sources(
        "query_knowledge",
        {
            "items": [
                {
                    "doc_id": "doc-1",
                    "title": "雷达校准手册",
                    "path": "运维/手册",
                    "chunk_index": 2,
                    "score": 0.031,
                    "excerpt": "校准前先做零点漂移检查。",
                }
            ],
            "total": 1,
        },
    )
    assert len(items) == 1
    assert items[0]["kind"] == "knowledge"
    assert items[0]["href"] == "/knowledge?doc=doc-1"
    assert items[0]["path"] == "运维/手册"
    assert items[0]["chunkIndex"] == 2
    assert items[0]["score"] == 0.031


def test_extract_web_sources_and_dedup() -> None:
    web = extract_sources(
        "web_search",
        {"results": [{"title": "官网", "url": "https://example.com", "snippet": "说明", "rerank_score": 0.87}]},
    )
    assert web[0]["kind"] == "web"
    assert web[0]["href"] == "https://example.com"
    assert web[0]["score"] == 0.87
    # 非检索工具不产生来源
    assert extract_sources("query_devices", {"items": [{"title": "edge-1"}]}) == []
    # 同一条结果合并去重
    merged = collect_sources([("query_knowledge", {"items": [{"doc_id": "d", "title": "手册"}]})] * 2)
    assert len(merged) == 1


@pytest.mark.asyncio
async def test_sources_land_on_last_assistant_bubble() -> None:
    """检索命中写在最后一条正文行；前面正文行无来源。真实 PG，测后清理。"""

    engine = create_db_engine(get_settings().database_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    sid = f"s_src_{uuid.uuid4().hex[:8]}"
    trace_id = f"trace-src-{uuid.uuid4().hex[:8]}"
    try:
        async with session_factory() as db:
            db.add(ChatSession(id=sid, title="来源测试", provider="deepseek", model="deepseek-flash", adk_user_id="user-1"))
            db.add(ObservationTurn(id=trace_id, session_id=sid, agent_id="agent-1", provider="deepseek", model="deepseek-flash", status="running"))
            await db.commit()
        async with session_factory() as db:
            persister = AdkFramePersister(db, sid, trace_id=trace_id)
            for frame in [
                SseFrame(event="assistant_delta", data={"message_id": "m1", "delta": "检索前", "partial": False}),
                SseFrame(event="tool_start", data={"tool_call_id": "c1", "name": "query_knowledge", "status": "pending", "arguments": {"q": "校准"}}),
                SseFrame(event="tool_end", data={
                    "tool_call_id": "c1", "name": "query_knowledge", "status": "success",
                    "duration_ms": 12, "error": "",
                    "result": {"items": [{"doc_id": "doc-1", "title": "雷达校准手册", "chunk_index": 0, "excerpt": "零点漂移检查"}], "total": 1},
                }),
                SseFrame(event="assistant_delta", data={"message_id": "m2", "delta": "按手册 [1] 操作", "partial": False}),
                SseFrame(event="done", data={}),
            ]:
                await persister.persist(frame)
            rows = list(
                (await db.execute(select(ChatMessage).where(ChatMessage.session_id == sid).order_by(ChatMessage.seq.asc())))
                .scalars().all()
            )
        messages = [r for r in rows if r.kind == "message"]
        assert len(messages) == 2
        assert messages[0].sources_json is None
        sources = json.loads(messages[1].sources_json or "[]")
        assert len(sources) == 1
        assert sources[0]["title"] == "雷达校准手册"
        # wire 同步下发 sources
        wire = message_to_wire(messages[1])
        assert wire["sources"][0]["title"] == "雷达校准手册"
    finally:
        async with session_factory() as db:
            rows = (await db.execute(select(ChatMessage).where(ChatMessage.session_id == sid))).scalars().all()
            for row in rows:
                await db.delete(row)
            session = await db.get(ChatSession, sid)
            if session:
                await db.delete(session)
            turn = await db.get(ObservationTurn, trace_id)
            if turn:
                await db.delete(turn)
            await db.commit()
        await engine.dispose()
