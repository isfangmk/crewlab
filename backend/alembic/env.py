"""Alembic 环境配置。

数据库 URL 唯一来源是 app.config.get_settings().database_url（异步 asyncpg），
Alembic 用同步引擎，这里转成 postgresql+psycopg://。不读 .env 以外的配置，
避免 alembic.ini 与实际运行库漂移。
"""

from __future__ import annotations

from alembic import context
from sqlalchemy import create_engine, pool

from app.config import get_settings
from app.models import Base  # 导入即注册全部 ORM 表到 Base.metadata

config = context.config

# 不调用 fileConfig：它会重置全局 logging（disable_existing_loggers），
# 把应用 logger 全部禁用，导致迁移后启动日志消失。Alembic 日志交给应用配置。

target_metadata = Base.metadata


def _sync_url() -> str:
    """异步 URL 转同步 psycopg URL，供 Alembic 的同步引擎使用。"""
    url = get_settings().database_url
    if url.startswith("postgresql+asyncpg://"):
        return url.replace("postgresql+asyncpg://", "postgresql+psycopg://", 1)
    if url.startswith("postgresql+psycopg://"):
        return url
    raise ValueError(f"Alembic 仅支持 PostgreSQL URL，当前: {url[:40]}")


def run_migrations_offline() -> None:
    """离线模式：只生成 SQL，不连库。"""
    context.configure(
        url=_sync_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """在线模式：同步引擎连库并执行迁移。"""
    connectable = create_engine(_sync_url(), poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            compare_server_default=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
