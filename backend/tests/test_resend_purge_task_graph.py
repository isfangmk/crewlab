"""编辑重发截断消息时级联清除该消息产出的任务图：真库 + 真 Redis，无 mock。

根因回归：消息按 seq 删除，但任务图是独立表，曾导致「对话卡删了、右栏旧图还在」。
用专属 session，结束由 conftest 按新增行差集精准清理，不污染用户数据。
"""

from __future__ import annotations

import asyncio
import uuid

from sqlalchemy import select

from app.adk_runtime.headless import WorkerBudget
from app.db import SessionLocal
from app.models.chat import ChatSession
from app.models.task_graph import TaskGraphNode, TaskGraphRun
from app.schemas.task_graph import TaskGraphNodeSpec, TaskGraphSpec
from app.services.chat import chat_service
from app.services.platform import notification_bus, redis_distributed
from app.services.taskgraph import task_graph_service

_PURGE_TEST_UID = 990024


def _spec(title: str) -> TaskGraphSpec:
    return TaskGraphSpec(
        title=title,
        question="验证重发清理",
        nodes=[TaskGraphNodeSpec(id="a", name="甲", target="查 A")],
    )


async def _add_submit_card(db, session_id: str, graph_uid: str) -> str:
    """造一条 submit_task_graph 成功的 tool_card，result 带 graph_uid。"""

    mid = f"tool-card-{uuid.uuid4().hex}"
    await chat_service._add_message(  # noqa: SLF001 — 测试用真实落库入口造数据
        db,
        message_id=mid,
        session_id=session_id,
        role="tool",
        kind="tool_card",
        content=None,
        tool_call={
            "id": f"call-{uuid.uuid4().hex}",
            "name": "submit_task_graph",
            "status": "success",
            "arguments": {},
            "result": {"graph_uid": graph_uid, "status": "draft"},
        },
    )
    return mid


async def test_resend_purges_graphs_after_anchor_keeps_before() -> None:
    """重发截断：锚点之后的图全清、锚点之前的图保留；Redis 键/节点/通知同步。"""

    sid = str(uuid.uuid4())
    uids: dict[str, str] = {}
    removed_graph_ids: list[int] = []

    async with SessionLocal() as db:
        db.add(
            ChatSession(
                id=sid,
                title="重发清图测试",
                provider="test",
                model="test",
                agent_id="default",
                adk_user_id="resend-purge-user",
                owner_user_id=_PURGE_TEST_UID,
            )
        )
        await db.commit()

        # 锚点之前的图（应保留）
        before = await task_graph_service.submit_graph(
            db, session_id=sid, spec=_spec("锚点前"), budget=WorkerBudget()
        )
        uids["before"] = before.graph_uid
        await _add_submit_card(db, sid, before.graph_uid)

        # 锚点用户消息
        anchor = f"user-{uuid.uuid4().hex}"
        await chat_service._add_message(  # noqa: SLF001
            db,
            message_id=anchor,
            session_id=sid,
            role="user",
            kind="message",
            content="重新生成我",
            tool_call=None,
        )

        # 锚点之后的两张图（应清除）
        for key in ("after1", "after2"):
            g = await task_graph_service.submit_graph(
                db, session_id=sid, spec=_spec(key), budget=WorkerBudget(),
                created_by=_PURGE_TEST_UID,
            )
            uids[key] = g.graph_uid
            removed_graph_ids.append(g.id)
            await _add_submit_card(db, sid, g.graph_uid)

        # 给待删图写入 Redis 状态/节点集合，验证清理覆盖这些键
        redis = redis_distributed.get_redis()
        after1 = uids["after1"]
        await task_graph_service._ensure_runtime(after1).set_running(True)  # noqa: SLF001
        await task_graph_service._ensure_runtime(after1).add_node_uid("node-1")  # noqa: SLF001

        content, _ = await chat_service.prepare_resend_from_user_message(db, sid, anchor)
        assert content == "重新生成我"

        rows = (await db.scalars(select(TaskGraphRun).where(TaskGraphRun.session_id == sid))).all()
        remaining = {r.graph_uid for r in rows}
        assert uids["before"] in remaining, "锚点之前的图不应被删"
        assert uids["after1"] not in remaining, "锚点之后的图应被清"
        assert uids["after2"] not in remaining, "锚点之后的所有图都应被清"

        # 节点随图 CASCADE 清除
        node_rows = (
            await db.scalars(
                select(TaskGraphNode).where(TaskGraphNode.graph_id.in_(removed_graph_ids))
            )
        ).all()
        assert not node_rows

        # Redis 状态与节点集合被清
        assert not await redis.exists(task_graph_service._state_key(after1))  # noqa: SLF001
        assert not await redis.exists(task_graph_service._nodes_key(after1))  # noqa: SLF001

        # 清图发出 graph_deleted 通知：工作台据此清掉已删图的选中/聚焦快照。
        notified: set[str] = set()

        async def drain_deleted() -> None:
            async for _sid, kind, payload in notification_bus.subscribe(_PURGE_TEST_UID, last_id="0-0"):
                if kind == "graph_deleted" and isinstance(payload.get("graph_uid"), str):
                    notified.add(payload["graph_uid"])
                    if len(notified) >= 2:
                        return

        try:
            await asyncio.wait_for(drain_deleted(), timeout=3.0)
        except asyncio.TimeoutError:
            pass
        assert uids["after1"] in notified
        assert uids["after2"] in notified

        # 本测试用了专属 uid 的通知流，精准清理，不污染别的用户/后续测试。
        await redis.delete(f"notify:{_PURGE_TEST_UID}")
