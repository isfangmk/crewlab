"""API 依赖：鉴权与角色。"""

from __future__ import annotations

from fastapi import Depends, Header, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.request_context import set_tenant_id, set_user_id
from app.services.platform.auth_service import AuthUser, resolve_bearer, resolve_user_id
from app.services.platform.internal_call import (
    ACTOR_HEADER,
    SECRET_HEADER,
    verify_internal_secret,
)


async def _resolve_effective_tenant(
    db: AsyncSession, user: AuthUser, requested: int | None
) -> int:
    """确定本次请求的有效租户：普通用户固定自己租户；平台 admin 可切换。"""
    from app.db import bypass_tenant_filter
    from app.models.tenant import Tenant
    from sqlalchemy import select

    if requested is None or not user.is_platform_admin or requested == user.tenant_id:
        return user.tenant_id
    with bypass_tenant_filter():
        tenant = await db.scalar(select(Tenant).where(Tenant.id == requested))
    if tenant is None or tenant.status != "active":
        raise HTTPException(status_code=403, detail="目标租户不存在或已禁用")
    return tenant.id


async def require_auth(
    authorization: str | None = Header(default=None),
    internal_secret: str | None = Header(default=None, alias=SECRET_HEADER),
    internal_actor: str | None = Header(default=None, alias=ACTOR_HEADER),
    x_tenant_id: int | None = Header(default=None, alias="X-Tenant-Id"),
    db: AsyncSession = Depends(get_db),
) -> AuthUser:
    """校验身份：外部走 Bearer Token；平台助手进程内调用走内部凭证。

    set_tenant_id 在鉴权后写入当前租户：
    - 普通用户：强制使用自己归属的租户，忽略 X-Tenant-Id；
    - 平台管理员：可用 X-Tenant-Id 切换到任意存在且启用的租户。
    """

    # 内部凭证分支：密钥对才认 actor，否则一律按外部 Bearer 处理
    if internal_secret is not None or internal_actor is not None:
        if not verify_internal_secret(internal_secret):
            raise HTTPException(status_code=401, detail="内部调用凭证无效")
        if not isinstance(internal_actor, str) or not internal_actor.isdigit():
            raise HTTPException(status_code=401, detail="内部调用身份无效")
        try:
            user = await resolve_user_id(db, int(internal_actor))
        except LookupError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        set_user_id(str(user.id))
        set_tenant_id(await _resolve_effective_tenant(db, user, x_tenant_id))
        return user

    if authorization is None:
        raise HTTPException(status_code=401, detail="缺少 Authorization")
    prefix = "Bearer "
    if not authorization.startswith(prefix):
        raise HTTPException(status_code=401, detail="Authorization 必须是 Bearer")
    raw = authorization[len(prefix) :]
    try:
        user = await resolve_bearer(db, raw)
    except LookupError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    set_user_id(str(user.id))
    set_tenant_id(await _resolve_effective_tenant(db, user, x_tenant_id))
    return user


async def require_admin(user: AuthUser = Depends(require_auth)) -> AuthUser:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="需要 admin 角色")
    return user


async def require_not_viewer(user: AuthUser = Depends(require_auth)) -> AuthUser:
    if user.role == "viewer":
        raise HTTPException(status_code=403, detail="只读用户不可执行此操作")
    return user


async def require_platform_admin(user: AuthUser = Depends(require_auth)) -> AuthUser:
    if not user.is_platform_admin:
        raise HTTPException(status_code=403, detail="需要平台管理员权限")
    return user
