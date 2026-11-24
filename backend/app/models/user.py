"""本地多用户与 API Token。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import AwareDateTime, Base, TenantScopedMixin


class User(TenantScopedMixin, Base):
    """工作台本地用户。固定归属一个租户；平台管理员通过 is_platform_admin 标记。"""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    __table_args__ = {"sqlite_autoincrement": True}
    # tenant_id 由 TenantScopedMixin 提供：与所有业务表一致，DB 层强制过滤，
    # 普通租户只能看到自己的用户（此前 User 未继承 mixin，导致跨租户可见）。
    email: Mapped[str] = mapped_column(String(256), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    # admin | developer | viewer（租户内角色）
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    # 平台超级管理员：可跨租户切换、管理租户（仅 bootstrap admin）
    is_platform_admin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    # active | disabled
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(
        AwareDateTime(), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        AwareDateTime(),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class ApiToken(Base):
    """登录签发的 Bearer Token（明文仅返回一次，库内存哈希）。"""

    __tablename__ = "api_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    __table_args__ = {"sqlite_autoincrement": True}
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        AwareDateTime(), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime | None] = mapped_column(AwareDateTime(), nullable=True)
