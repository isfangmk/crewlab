"""数据库引擎与会话工厂。

业务数据库只支持 PostgreSQL（postgresql+asyncpg://…），由 DATABASE_URL 指定。
向量存储不在这里：见 app.vector_store，与业务库分离、独立配置。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session, with_loader_criteria

from app.config import get_settings
from app.request_context import get_tenant_id
from app.models.base import TenantScopedMixin

# 系统级跨租户逃生阀：仅 bootstrap / 迁移等明确需要全局读写的路径使用。
# 普通请求路径禁止设置，否则会绕过隔离。
_bypass_tenant_filter: ContextVar[bool] = ContextVar("bypass_tenant_filter", default=False)


@contextmanager
def bypass_tenant_filter():
    """临时关闭租户过滤（仅限启动引导/迁移脚本，勿用于请求处理）。"""
    token = _bypass_tenant_filter.set(True)
    try:
        yield
    finally:
        _bypass_tenant_filter.reset(token)


def _install_tenant_filter() -> None:
    """在同步 Session 上注册 ORM 级强制租户过滤。

    所有 query/select/get 都经 do_orm_execute，对 TenantScopedMixin 实体自动
    注入 WHERE tenant_id = 当前租户；get() 同样生效（已实测）。
    with_loader_criteria 只作用于匹配实体，全局表（users/tenants）不受影响。

    写入路径不走这里——由 TenantScopedMixin 的列 default 强制要求租户上下文。
    无租户上下文的读（登录查 users、启动引导）不加过滤，靠 bypass 与写入侧 require
    两道约束保证不越权。
    """

    @event.listens_for(Session, "do_orm_execute")
    def _filter_by_tenant(execute_state):
        if not execute_state.is_select:
            return
        if _bypass_tenant_filter.get():
            return
        tenant_id = get_tenant_id()
        if tenant_id is None:
            return
        execute_state.statement = execute_state.statement.options(
            with_loader_criteria(
                TenantScopedMixin,
                lambda cls: cls.tenant_id == tenant_id,
                include_aliases=True,
            )
        )


_install_tenant_filter()


def create_db_engine(database_url: str, **engine_kwargs) -> AsyncEngine:
    """按 URL 建异步引擎；非 PostgreSQL 协议显式失败。

    所有调用方（业务、测试、脚本）都必须经过本工厂；自建引擎会绕过统一配置。
    """

    if not database_url.startswith("postgresql"):
        raise ValueError(f"仅支持 PostgreSQL DATABASE_URL，当前: {database_url}")
    kwargs = {"pool_pre_ping": True}
    kwargs.update(engine_kwargs)
    return create_async_engine(database_url, **kwargs)


_settings = get_settings()
engine = create_db_engine(_settings.database_url)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI 依赖：请求级 AsyncSession。"""

    async with SessionLocal() as session:
        yield session
