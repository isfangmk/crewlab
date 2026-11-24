"""ORM 基类与跨方言类型。"""

from datetime import timezone

from sqlalchemy import DateTime, ForeignKey, Integer, types
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.request_context import require_tenant_id


class Base(DeclarativeBase):
    """所有业务表的声明基类。"""


class TenantScopedMixin:
    """租户隔离表的公共列：tenant_id。

    两道防线收口于此，业务表只需继承：
    - 写入：SQLAlchemy 列级 default 在每次 INSERT 时从请求上下文取当前租户，
      漏写 tenant_id 也不会落到默认值；上下文缺失直接抛错（禁止无租户放行）。
    - 读取：`app.db` 注册的 do_orm_execute + with_loader_criteria 按 mixin 统一注入
      WHERE tenant_id = 当前租户，漏写 where 也查不到别家数据。

    server_default=1 仅用于存量库加列时回填到默认租户；应用层始终显式赋值。
    """

    tenant_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        server_default="1",
        default=lambda: require_tenant_id(),
    )


class AwareDateTime(types.TypeDecorator):
    """跨方言 DateTime(timezone=True)。

    PG(asyncpg) 读回带时区的 datetime，SQLite 读回 naive；
    统一在读取时补 UTC，业务代码始终拿到 aware 值，混比不再抛 TypeError。
    写入口径不变：SQLite 落 UTC 墙钟时间，func.now() 落 CURRENT_TIMESTAMP（UTC）。
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_result_value(self, value, dialect):
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value
