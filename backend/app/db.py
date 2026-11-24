"""数据库引擎与会话工厂。

业务数据库支持两种实现，由 DATABASE_URL 决定：
  - postgresql+asyncpg://…  原生 PG（生产口径）
  - sqlite+aiosqlite:///…   本地 SQLite（开发/无中间件环境）

向量存储不在这里：见 app.vector_store，与业务库分离、独立配置。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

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


def _tune_sqlite_sync_engine(engine: AsyncEngine) -> AsyncEngine:
    """SQLite 连接级 PRAGMA：FK 级联、写锁等待、WAL。

    ORM 里 passive_deletes=True 依赖数据库侧 CASCADE，
    SQLite 默认不开启外键约束，必须逐连接打开。
    """

    @event.listens_for(engine.sync_engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _record) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()

    return engine


def _ensure_sqlite_parent_dir(database_url: str) -> None:
    """SQLite 文件的父目录不存在时先建好；sqlite3 不会自动创建多级目录。"""

    if "?" in database_url:
        database_url = database_url.split("?", 1)[0]
    marker = ":///"
    if marker not in database_url:
        raise ValueError(f"DATABASE_URL 缺少文件路径: {database_url}")
    path = database_url.split(marker, 1)[1]
    if path in ("", ":memory:"):
        return
    Path(path).parent.mkdir(parents=True, exist_ok=True)


def create_db_engine(database_url: str, **engine_kwargs) -> AsyncEngine:
    """按 URL 协议建异步引擎；未知协议显式失败。

    SQLite 的连接级 PRAGMA（FK / busy_timeout / WAL）在这里统一打上，
    所有调用方（业务、测试、脚本）都必须经过本工厂：
    自建引擎会丢掉 FK 级联，让 passive_deletes=True 依赖的
    数据库侧 CASCADE 失效，删除主行后留下孤儿子行。
    """

    if database_url.startswith("sqlite"):
        _ensure_sqlite_parent_dir(database_url)
        # busy_timeout 由连接 PRAGMA 统一设置，不再用 sqlite3.connect
        # 的 timeout 参数（同一机制，两处配置会漂移）
        kwargs: dict = {"pool_pre_ping": True}
        kwargs.update(engine_kwargs)
        engine = create_async_engine(database_url, **kwargs)
        return _tune_sqlite_sync_engine(engine)
    if database_url.startswith("postgresql"):
        kwargs = {"pool_pre_ping": True}
        kwargs.update(engine_kwargs)
        return create_async_engine(database_url, **kwargs)
    raise ValueError(f"不支持的 DATABASE_URL: {database_url}")


_settings = get_settings()
engine = create_db_engine(_settings.database_url)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI 依赖：请求级 AsyncSession。"""

    async with SessionLocal() as session:
        yield session
