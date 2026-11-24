"""后台任务的租户上下文辅助。

后台任务运行在独立 Task，读不到 HTTP 请求写入的 ContextVar。
两类任务：
1. 定点任务（eval_runner / workflow_runner / resume）：由 API 启动时把 tenant_id
   显式作为参数传入，内部用 `with tenant_session(tenant_id)` 建立会话。
2. 全局循环（trigger_scheduler / mcp_health / vault_sync）：遍历所有租户，
   每个租户用 `with tenant_session(t.id)` 处理一轮。
"""

from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager
from typing import Iterator

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal
from app.request_context import set_tenant_id, tenant_id_var


@contextmanager
def tenant_scope(tenant_id: int) -> Iterator[None]:
    """仅设置租户上下文（不碰会话）；供自带会话的后台循环包裹一轮处理。"""

    token = set_tenant_id(tenant_id)
    try:
        yield
    finally:
        tenant_id_var.reset(token)


@asynccontextmanager
async def tenant_session(tenant_id: int):
    """在指定租户上下文里开一个会话；退出时恢复原租户。"""
    with tenant_scope(tenant_id):
        async with SessionLocal() as db:
            yield db


async def list_tenant_ids() -> list[int]:
    """列出所有活跃租户 id（供全局循环遍历）。"""
    from app.models.tenant import Tenant
    from app.db import bypass_tenant_filter
    from sqlalchemy import select

    with bypass_tenant_filter():
        async with SessionLocal() as db:
            rows = await db.execute(
                select(Tenant.id).where(Tenant.status == "active")
            )
            return list(rows.scalars())
