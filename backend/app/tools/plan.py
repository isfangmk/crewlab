"""任务列表工具：模型声明步骤、逐步标记状态；写库并向本回合推 plan_updated 帧。

会话级持久（跨回合保留），状态机 todo→running→done/failed。
重建计划时保留已完成项的状态与结论，其余重置。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import select

from app.db import SessionLocal
from app.models.collaboration import PlanItem
from app.services.platform.redis_distributed import RedisLock

logger = logging.getLogger(__name__)

_VALID_STATUS = frozenset({"todo", "running", "done", "failed"})


def _session_id(tool_context: Any) -> str:
    session = getattr(tool_context, "session", None) if tool_context is not None else None
    return str(getattr(session, "id", "") or "")


def _lock(session_id: str) -> RedisLock:
    """会话级写锁：同一会话的多个工具调用串行写，避免并发重建/标记交错。

    用 Redis 分布式锁而非进程内字典：服务是多 worker 的，进程内锁在别的 worker
    上无效——同一会话在两个 worker 并发重建计划仍会交错写坏。
    """

    return RedisLock(f"plan:{session_id}")


def _wire(item: PlanItem) -> dict[str, Any]:
    return {
        "key": item.item_key,
        "title": item.title,
        "executor": item.executor,
        "status": item.status,
        "result": item.result,
        "error": item.error,
        "seq": item.seq,
    }


async def _load_items(db: Any, session_id: str) -> list[PlanItem]:
    result = await db.execute(
        select(PlanItem).where(PlanItem.session_id == session_id).order_by(PlanItem.seq)
    )
    return list(result.scalars().all())


async def _publish(session_id: str, items: list[PlanItem]) -> None:
    """向本会话的活跃回合推计划快照；无活跃回合时只落库（重开页面靠 GET 拉取）。"""
    from app.services.chat import chat_stream_bus

    turn = await chat_stream_bus.active_turn(session_id)
    if turn is None:
        logger.info("计划变更无活跃回合，仅落库 session_id=%s", session_id)
        return
    data = {
        "session_id": session_id,
        "items": [_wire(item) for item in items],
    }
    await chat_stream_bus.publish(turn["turn_id"], event="plan_updated", data=data)
    logger.info("计划帧已发布 session_id=%s turn_id=%s items=%s", session_id, turn["turn_id"], len(items))


def _parse_items(items_json: str) -> list[dict[str, str]]:
    try:
        raw = json.loads(items_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"items_json 不是合法 JSON: {exc}") from exc
    if not isinstance(raw, list) or len(raw) == 0:
        raise ValueError("items_json 必须是非空数组")
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise ValueError(f"第 {index + 1} 项不是对象")
        key = str(entry.get("key", "")).strip()
        title = str(entry.get("title", "")).strip()
        if not key or not title:
            raise ValueError(f"第 {index + 1} 项缺少 key 或 title")
        if key in seen:
            raise ValueError(f"item_key 重复: {key}")
        seen.add(key)
        items.append(
            {
                "key": key,
                "title": title,
                "executor": str(entry.get("executor", "") or "").strip(),
            }
        )
    return items


async def update_plan(items_json: str, tool_context: Any = None) -> dict:
    """一次性声明计划的步骤。

    items_json: JSON 数组，每项 {key, title, executor?}；key 在同一计划内唯一，
    title 是步骤描述，executor 是执行者角色名。重建时保留已完成步骤的状态与结论。
    """

    session_id = _session_id(tool_context)
    if not session_id:
        raise ValueError("update_plan 需要会话上下文")
    parsed = _parse_items(items_json)
    async with _lock(session_id):
        async with SessionLocal() as db:
            old = {item.item_key: item for item in await _load_items(db, session_id)}
            for row in await _load_items(db, session_id):
                await db.delete(row)
            new_items: list[PlanItem] = []
            for seq, spec in enumerate(parsed):
                previous = old.get(spec["key"])
                keep_done = previous is not None and previous.status in ("done", "failed")
                item = PlanItem(
                    session_id=session_id,
                    seq=seq,
                    item_key=spec["key"],
                    title=spec["title"],
                    executor=spec["executor"],
                    status=previous.status if keep_done else "todo",
                    result=previous.result if keep_done else None,
                    error=previous.error if keep_done else None,
                )
                db.add(item)
                new_items.append(item)
            await db.commit()
            for item in new_items:
                await db.refresh(item)
            await _publish(session_id, new_items)
    logger.info("计划已更新 session_id=%s items=%s", session_id, len(new_items))
    return {"status": "ok", "items": [_wire(item) for item in new_items]}


async def mark_plan_item(
    item_key: str, status: str, result: str = "", tool_context: Any = None
) -> dict:
    """更新某一步的状态与结论。

    item_key: update_plan 声明的步骤 key。status 取 todo/running/done/failed。
    result: 该步骤的结论或失败原因，写入后用户可在计划浮层看到。
    """

    session_id = _session_id(tool_context)
    if not session_id:
        raise ValueError("mark_plan_item 需要会话上下文")
    if status not in _VALID_STATUS:
        raise ValueError(f"status 必须是 {sorted(_VALID_STATUS)} 之一")
    async with _lock(session_id):
        async with SessionLocal() as db:
            items = await _load_items(db, session_id)
            target = next((item for item in items if item.item_key == item_key), None)
            if target is None:
                raise LookupError(f"计划步骤不存在: {item_key}")
            target.status = status
            if status == "done":
                target.result = result or None
                target.error = None
            elif status == "failed":
                target.error = result or None
                target.result = None
            elif result:
                target.result = result
            await db.commit()
            await db.refresh(target)
            await _publish(session_id, items)
    logger.info("计划项已更新 session_id=%s key=%s status=%s", session_id, item_key, status)
    return {"status": "ok", "item": _wire(target)}


async def clear_plan(tool_context: Any = None) -> dict:
    """清空当前会话的计划。"""

    session_id = _session_id(tool_context)
    if not session_id:
        raise ValueError("clear_plan 需要会话上下文")
    async with _lock(session_id):
        async with SessionLocal() as db:
            for item in await _load_items(db, session_id):
                await db.delete(item)
            await db.commit()
            await _publish(session_id, [])
    logger.info("计划已清空 session_id=%s", session_id)
    return {"status": "ok", "items": []}
