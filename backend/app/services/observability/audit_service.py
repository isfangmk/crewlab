"""审计日志写入。

审计走自己的会话：写一条立刻提交，不掺进调用方的事务。
审计要求「操作发生即落库」，独立会话的提交边界只属于这一条记录；
复用请求级会话会把服务层未收尾的改动一起提交，事务边界就没了。
"""

from __future__ import annotations

import json
import logging

from app.db import SessionLocal
from app.models.audit import AuditLog
from app.request_context import get_request_id

logger = logging.getLogger(__name__)

_DETAIL_LIMIT = 500


def detail_summary(value: object) -> str:
    """审计用的值摘要：截断到固定长度，避免整份工具输出写进日志表。"""

    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= _DETAIL_LIMIT else text[:_DETAIL_LIMIT] + "…"


async def write_audit(
    *,
    actor_user_id: int | None,
    action: str,
    resource_type: str,
    resource_id: str = "",
    detail: dict | None = None,
    session_factory=None,
) -> None:
    """写一条审计。session_factory 可选：独立事件循环里的调用方（如技能沙箱）
    传 NullPool 会话工厂，避免全局 engine 的池化连接跨 loop 复用。"""
    if action == "":
        raise ValueError("action 不能为空")
    if resource_type == "":
        raise ValueError("resource_type 不能为空")
    payload = detail if detail is not None else {}
    row = AuditLog(
        actor_user_id=actor_user_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        detail_json=json.dumps(payload, ensure_ascii=False),
        request_id=get_request_id(),
    )
    async with (session_factory or SessionLocal)() as db:
        db.add(row)
        await db.commit()
    logger.info(
        "审计写入 action=%s resource=%s/%s actor=%s",
        action,
        resource_type,
        resource_id,
        actor_user_id,
    )
