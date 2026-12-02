"""计划服务：计划条目的读写与状态推进。

计划是独立能力：模型建计划、逐项推进，不涉及任何子代理。
条目状态推进有明确的状态机：todo → running → done/failed，
不允许多步跳转之外的状态变化。

数据访问直接走 SQLAlchemy，与本项目其他服务一致。
"""
from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.plan import PlanItem

logger = logging.getLogger(__name__)

PLAN_STATUSES = ("todo", "running", "done", "failed")

# 允许的状态迁移：todo 可直接到 done/failed，running 可到 done/failed。
_ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "todo": {"running", "done", "failed"},
    "running": {"done", "failed"},
    "done": set(),
    "failed": set(),
}


class PlanService:
    """计划条目的用例编排。"""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def list_items(self, session_id: str) -> list[PlanItem]:
        """列出会话的全部计划条目。"""
        stmt = (
            select(PlanItem)
            .where(PlanItem.session_id == session_id)
            .order_by(PlanItem.seq, PlanItem.created_at)
        )
        return list((await self._db.execute(stmt)).scalars().all())

    async def replace_plan(
        self, session_id: str, items: list[dict[str, str]]
    ) -> list[PlanItem]:
        """用声明整体替换会话计划；已完成条目的状态与结论保留。"""
        existing = {row.item_key: row for row in await self.list_items(session_id)}
        await self._db.execute(delete(PlanItem).where(PlanItem.session_id == session_id))
        await self._db.flush()
        created: list[PlanItem] = []
        for index, item in enumerate(items):
            prior = existing.get(item["item_key"])
            status = "todo"
            result = ""
            if prior is not None and prior.status in ("done", "failed"):
                # 已完成的条目保留状态与结论——重建计划不该抹掉已完成的工作
                status = prior.status
                result = prior.result
            row = PlanItem(
                session_id=session_id,
                seq=index,
                item_key=item["item_key"],
                title=item.get("title", ""),
                executor=item.get("executor", ""),
                status=status,
                result=result,
            )
            self._db.add(row)
            created.append(row)
        await self._db.flush()
        logger.info("计划替换 session_id=%s 条目=%s", session_id, len(created))
        return created

    async def update_item(
        self,
        session_id: str,
        item_key: str,
        *,
        status: str | None = None,
        result: str = "",
        executor: str = "",
    ) -> PlanItem:
        """更新单个条目状态与结论；非法状态迁移显式失败。"""
        if status is not None and status not in PLAN_STATUSES:
            raise ValueError(f"计划状态非法：{status}；只允许 {'/'.join(PLAN_STATUSES)}")
        stmt = select(PlanItem).where(
            PlanItem.session_id == session_id, PlanItem.item_key == item_key
        )
        row = (await self._db.execute(stmt)).scalar_one_or_none()
        if row is None:
            # 错误里带上现有条目的标识，模型据此改正再调
            current = await self.list_items(session_id)
            available = [item.item_key for item in current]
            hint = f"；现有条目={available}" if available else "；当前没有计划条目"
            raise LookupError(f"计划条目不存在：{item_key}{hint}")
        if status is not None:
            if status not in _ALLOWED_TRANSITIONS.get(row.status, set()):
                raise ValueError(f"计划状态不能从 {row.status} 变为 {status}")
            row.status = status
        if result:
            row.result = result
        if executor:
            row.executor = executor
        await self._db.flush()
        logger.info(
            "计划条目更新 session_id=%s key=%s status=%s", session_id, item_key, row.status
        )
        return row

    async def clear(self, session_id: str) -> None:
        """清空会话计划。"""
        await self._db.execute(delete(PlanItem).where(PlanItem.session_id == session_id))
        await self._db.flush()
        logger.info("计划清空 session_id=%s", session_id)


def parse_plan_items(items_json: str) -> list[dict[str, str]]:
    """解析模型给的计划声明。

    每项形如 {"key","title","executor"}；executor 可空（不指定执行者）。
    非法声明直接抛错，让模型看到原因后自行修正。
    """
    try:
        raw = json.loads(items_json or "[]")
    except ValueError as exc:
        raise ValueError(f"计划声明不是合法 JSON：{exc}") from exc
    if not isinstance(raw, list):
        raise ValueError("计划声明必须是数组")
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            raise ValueError("计划声明的每一项必须是对象")
        key = str(entry.get("key", "")).strip()
        if key == "":
            raise ValueError("计划声明缺少 key")
        if key in seen:
            raise ValueError(f"计划条目 key 重复：{key}")
        seen.add(key)
        items.append(
            {
                "item_key": key,
                "title": str(entry.get("title", "")).strip(),
                "executor": str(entry.get("executor", "")).strip(),
            }
        )
    return items


def plan_items_to_wire(rows: list[PlanItem]) -> list[dict[str, Any]]:
    """计划条目转前端 wire 形状。"""
    return [
        {
            "key": row.item_key,
            "title": row.title,
            "executor": row.executor,
            "status": row.status,
            "result": row.result,
            "seq": row.seq,
        }
        for row in rows
    ]
