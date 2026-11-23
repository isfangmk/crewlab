"""对话式改图：提案校验、草稿落库、通知与草稿门控。

不 mock DB/Redis：真库建图、真通知总线订阅验证；不涉及模型推理
（审批门控是框架层行为，这里验证审批通过后的工具本体落库逻辑）。
用专属 session_id / uid，conftest 的 autouse 夹具精准清理新增行。
"""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from sqlalchemy import select

from app.adk_runtime.headless import WorkerBudget
from app.db import SessionLocal
from app.models.chat import ChatSession
from app.models.task_graph import TaskGraphNode, TaskGraphRun
from app.schemas.task_graph import TaskGraphNodeSpec, TaskGraphSpec, apply_changes
from app.services.platform import notification_bus
from app.services.taskgraph import task_graph_service
from app.tools.task_graph import propose_task_graph_change


def _spec() -> TaskGraphSpec:
    return TaskGraphSpec(
        title="改图测试",
        question="验证增量变更",
        nodes=[
            TaskGraphNodeSpec(id="A", name="查 A", target="查 A"),
            TaskGraphNodeSpec(id="B", name="查 B", target="查 B", depends_on=["A"]),
        ],
    )


async def _subscribe_once(uid: int, kind: str, timeout: float = 3.0) -> dict | None:
    """订阅用户通知流，收一条指定 kind 的 payload（走真 Redis）。"""
    found: dict | None = None

    async def drain() -> None:
        nonlocal found
        async for _sid, k, payload in notification_bus.subscribe(uid, last_id="0-0"):
            if k == kind:
                found = payload
                return

    try:
        await asyncio.wait_for(drain(), timeout=timeout)
    except asyncio.TimeoutError:
        pass
    return found


async def test_apply_changes_is_pure_and_validates() -> None:
    """纯函数：增改删与环校验；不改原 spec。"""
    spec = _spec()
    proposal = {
        "changes": [
            {"op": "update_node", "id": "B", "name": "改成查日志"},
            {"op": "add_node", "node": {"id": "C", "target": "查 C", "depends_on": ["B"]}},
        ]
    }
    from app.schemas.task_graph import TaskGraphChangeProposal

    out = apply_changes(spec, TaskGraphChangeProposal.model_validate(proposal))
    assert [n.id for n in out.nodes] == ["A", "B", "C"]
    assert out.nodes[1].name == "改成查日志"
    # 原 spec 未被改（纯函数用 model_copy）
    assert spec.nodes[1].name == "查 B"
    assert [n.id for n in spec.nodes] == ["A", "B"]

    # 成环变更被 TaskGraphSpec 校验拒绝
    from pydantic import ValidationError

    with pytest.raises((ValidationError, ValueError)):
        apply_changes(
            spec,
            TaskGraphChangeProposal.model_validate(
                {"changes": [{"op": "add_edge", "source": "B", "target": "A"}]}
            ),
        )


async def test_propose_change_updates_draft_and_notifies() -> None:
    """提案工具：定位会话草稿 → 应用变更落库 → 发 graph_updated 通知。"""
    session_id = f"tg-change-{uuid.uuid4().hex[:8]}"
    uid = abs(hash(session_id)) % 1_000_000
    async with SessionLocal() as db:
        db.add(
            ChatSession(
                id=session_id,
                title="改图测试",
                provider="test",
                model="test",
                agent_id="default",
                adk_user_id="tg-change-user",
                owner_user_id=uid,
            )
        )
        await db.commit()

    async with SessionLocal() as db:
        graph = await task_graph_service.submit_graph(
            db,
            session_id=session_id,
            spec=_spec(),
            budget=WorkerBudget(max_steps=1, timeout_seconds=10, token_budget=1000),
            created_by=uid,
        )
        graph_uid = graph.graph_uid

    # 通知先订阅（后台任务），再调用提案工具
    notify_task = asyncio.create_task(_subscribe_once(uid, "graph_updated"))
    await asyncio.sleep(0.05)

    class _Session:
        id = session_id

    class _Ctx:
        session = _Session()

    changes = json.dumps(
        [
            {"op": "update_node", "id": "B", "name": "改成查错误日志"},
            {"op": "add_node", "node": {"id": "C", "target": "查 C", "depends_on": ["B"]}},
        ],
        ensure_ascii=False,
    )
    result = await propose_task_graph_change(changes, graph_uid=graph_uid, tool_context=_Ctx())
    assert "error" not in result, result
    assert result["graph_uid"] == graph_uid

    # 草稿节点确实变更：B 改名、新增 C 且依赖 B
    async with SessionLocal() as db:
        rows = (
            await db.scalars(
                select(TaskGraphNode).where(TaskGraphNode.graph_id == graph.id)
            )
        ).all()
        by_local = {r.local_id: r for r in rows}
        assert set(by_local) == {"A", "B", "C"}
        assert by_local["B"].name == "改成查错误日志"
        assert json.loads(by_local["C"].depends_on_json) == ["B"]
        # 重取图确认整图快照已更新
        fresh = await db.get(TaskGraphRun, graph.id)
        spec_snapshot = json.loads(fresh.spec_json or "{}")
        assert {n["id"] for n in spec_snapshot["nodes"]} == {"A", "B", "C"}

    try:
        payload = await notify_task
    finally:
        notify_task.cancel()
        try:
            await notify_task
        except asyncio.CancelledError:
            pass
    assert payload is not None and payload.get("graph_uid") == graph_uid

    # 非草稿态拒绝：把图置 running 后再提案
    async with SessionLocal() as db:
        row = await db.get(TaskGraphRun, graph.id)
        assert row is not None
        row.status = "running"
        await db.commit()
    result2 = await propose_task_graph_change(changes, graph_uid=graph_uid, tool_context=_Ctx())
    assert "error" in result2
    assert "已开始执行" in result2["error"]
