"""任务列表工具状态机：真 DB，覆盖重建保留已完成项、标记状态、清空。

不 mock DB；不依赖 LLM（工具函数直接调用）。conftest 提供租户上下文与清理夹具。
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.tools.plan import clear_plan, mark_plan_item, update_plan


def _ctx(session_id: str) -> SimpleNamespace:
    return SimpleNamespace(session=SimpleNamespace(id=session_id))


@pytest.mark.asyncio
async def test_plan_state_machine() -> None:
    # 造真会话行：plan_items.session_id 有 FK
    from app.db import SessionLocal
    from app.models.chat import ChatSession

    async with SessionLocal() as db:
        session = ChatSession(
            id="plan-test-" + __import__("uuid").uuid4().hex[:8],
            title="plan test",
            provider="p",
            model="m",
            agent_id="default",
            adk_user_id="1",
        )
        db.add(session)
        await db.commit()
    sid = session.id
    ctx = _ctx(sid)

    items = [
        {"key": "a", "title": "第一步", "executor": "代理A"},
        {"key": "b", "title": "第二步", "executor": "代理B"},
    ]
    created = await update_plan(json.dumps(items, ensure_ascii=False), tool_context=ctx)
    assert [item["key"] for item in created["items"]] == ["a", "b"]
    assert all(item["status"] == "todo" for item in created["items"])

    await mark_plan_item("a", "done", "结论A", tool_context=ctx)
    await mark_plan_item("b", "running", tool_context=ctx)

    # 重建：a 已完成保留状态与结论；b 非完成态被重置为 todo
    rebuilt = await update_plan(json.dumps(items, ensure_ascii=False), tool_context=ctx)
    by_key = {item["key"]: item for item in rebuilt["items"]}
    assert by_key["a"]["status"] == "done"
    assert by_key["a"]["result"] == "结论A"
    assert by_key["b"]["status"] == "todo"

    cleared = await clear_plan(tool_context=ctx)
    assert cleared["items"] == []

    from app.models.collaboration import PlanItem
    from sqlalchemy import select

    async with SessionLocal() as db:
        rows = (await db.execute(select(PlanItem).where(PlanItem.session_id == sid))).scalars().all()
        assert rows == []
