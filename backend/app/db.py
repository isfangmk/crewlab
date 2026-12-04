"""数据库引擎与会话工厂。

业务数据库只支持 PostgreSQL（postgresql+asyncpg://…），由 DATABASE_URL 指定。
向量存储不在这里：见 app.vector_store，与业务库分离、独立配置。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy import event, inspect
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Mapper, Session, with_loader_criteria

from app.config import get_settings
from app.models.base import TenantScopedMixin
from app.request_context import get_tenant_id

logger = logging.getLogger(__name__)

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


def _scoped_mapper(mapper: Mapper | None) -> bool:
    """判断 ORM 映射实体是否继承租户隔离列；全局表不受过滤影响。"""
    return mapper is not None and issubclass(mapper.class_, TenantScopedMixin)


def _scopes_from_entities(statement) -> set[type]:
    """从 column_descriptions 收集实体列对应的租户实体。

    bind_mapper 只指向最左表，多表 join 会漏掉右侧租户表；
    从 column_descriptions 取实体才能覆盖全部被查询的租户表。
    """
    scopes: set[type] = set()
    for desc in statement.column_descriptions:
        entity = desc.get("entity")
        if entity is None:
            continue
        inspected = inspect(entity, raiseerr=False)
        mapper = getattr(inspected, "mapper", None) if inspected is not None else None
        if mapper is None and hasattr(entity, "__mapper__"):
            mapper = entity.__mapper__
        if mapper is not None and _scoped_mapper(mapper):
            scopes.add(mapper.class_)
    return scopes


def _scopes_from_fromclause(element, scopes: set[type]) -> None:
    """递归收集 FROM 子句涉及的租户实体。

    聚合计数（`select(func.count()).select_from(Entity)`）的
    column_descriptions 里 entity 为 None，租户表只出现在 FROM 侧；
    漏掉它会让 count 不过滤而行集过滤，分页总数跨租户虚高。
    """
    if hasattr(element, "left") and hasattr(element, "right"):
        # Join / outer join：左右两侧都可能带租户表
        _scopes_from_fromclause(element.left, scopes)
        _scopes_from_fromclause(element.right, scopes)
        return
    # ORM 标注的 FROM 元素自带 entity_namespace；identity 与 mapper.local_table
    # 对不上（AnnotatedTable 是包装），只能按标注取实体。
    entity = getattr(element, "entity_namespace", None)
    if entity is None:
        return
    inspected = inspect(entity, raiseerr=False)
    mapper = getattr(inspected, "mapper", None) if inspected is not None else None
    if mapper is not None and _scoped_mapper(mapper):
        scopes.add(mapper.class_)


def _select_scopes(statement) -> set[type]:
    """收集本次 SELECT 实际触及的租户实体（实体列 + FROM 侧聚合）。

    两处都要看：实体查询走 column_descriptions；
    聚合计数的租户表只在 FROM 子句里，必须反查映射类。
    """
    scopes = _scopes_from_entities(statement)
    for from_clause in statement.get_final_froms():
        _scopes_from_fromclause(from_clause, scopes)
    return scopes


def _install_tenant_filter() -> None:
    """在同步 Session 上注册 ORM 级强制租户过滤。

    所有 query/select/get 都经 do_orm_execute：SELECT 用 with_loader_criteria
    注入 WHERE tenant_id = 当前租户（含 get、别名与聚合列）；UPDATE/DELETE
    因 with_loader_criteria 不适用 DML，直接改写 statement 追加 tenant 谓词。

    租户上下文缺失且未显式 bypass 时，触及租户表的 SELECT/DML 一律抛错，
    杜绝「无上下文即不过滤」的越权放行。全局表（tenants 等）不带隔离列，不受影响。
    """

    @event.listens_for(Session, "do_orm_execute")
    def _filter_by_tenant(execute_state):
        if _bypass_tenant_filter.get():
            return
        tenant_id = get_tenant_id()

        if execute_state.is_select:
            scopes = _select_scopes(execute_state.statement)
            if not scopes:
                return
            if tenant_id is None:
                # 显式失败：禁止无租户上下文读租户表，由调用方补 set_tenant_id
                raise RuntimeError("缺少租户上下文，禁止跨租户查询")
            execute_state.statement = execute_state.statement.options(
                with_loader_criteria(
                    TenantScopedMixin,
                    lambda cls: cls.tenant_id == tenant_id,
                    include_aliases=True,
                )
            )
            return

        if execute_state.is_update or execute_state.is_delete:
            if not _scoped_mapper(execute_state.bind_mapper):
                return
            if tenant_id is None:
                # 显式失败：禁止无租户上下文写租户表，避免裸 UPDATE/DELETE 改全库
                raise RuntimeError("缺少租户上下文，禁止跨租户写入")
            cls = execute_state.bind_mapper.class_
            execute_state.statement = execute_state.statement.where(
                cls.tenant_id == tenant_id
            )
            logger.debug(
                "租户过滤注入 DML kind=%s tenant_id=%s table=%s",
                "UPDATE" if execute_state.is_update else "DELETE",
                tenant_id,
                cls.__tablename__,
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
