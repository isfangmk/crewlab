"""请求上下文：request_id / user_id / session_id / tenant_id，供日志、审计与数据隔离读取。"""

from __future__ import annotations

from contextvars import ContextVar

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")
user_id_var: ContextVar[str] = ContextVar("user_id", default="-")
session_id_var: ContextVar[str] = ContextVar("session_id", default="-")
# 当前租户 id：DB 层强制过滤与写入打标的唯一身份来源。
# None 表示未设置（后台任务须显式设置）；禁止静默回落为「不过滤」。
tenant_id_var: ContextVar[int | None] = ContextVar("tenant_id", default=None)


def set_request_id(value: str) -> None:
    request_id_var.set(value)


def set_user_id(value: str) -> None:
    user_id_var.set(value)


def set_session_id(value: str) -> None:
    session_id_var.set(value)


def set_tenant_id(value: int | None):
    """设置租户，返回 token 供 contextvars.reset 恢复。"""
    return tenant_id_var.set(value)


def get_request_id() -> str:
    return request_id_var.get()


def get_tenant_id() -> int | None:
    return tenant_id_var.get()


def require_tenant_id() -> int:
    """取当前租户；未设置直接抛错，避免无租户上下文导致越权或数据落错库。"""
    value = tenant_id_var.get()
    if value is None:
        raise RuntimeError("租户上下文未设置：拒绝在无 tenant_id 的情况下读写租户数据")
    return value
