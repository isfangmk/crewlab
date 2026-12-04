"""API 依赖：鉴权与角色。"""

from __future__ import annotations

import logging

from fastapi import Depends, Header, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.request_context import set_tenant_id, set_user_id, tenant_id_var
from app.services.observability.audit_service import write_audit
from app.services.platform.auth_service import AuthUser, resolve_bearer, resolve_user_id
from app.services.platform.internal_call import (
    ACTOR_HEADER,
    SECRET_HEADER,
    verify_internal_secret,
)

logger = logging.getLogger(__name__)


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
        reason = "租户不存在" if tenant is None else "租户已禁用"
        # 切换失败同样留痕：谁、从哪个租户、切到哪、原因
        logger.warning(
            "管理员跨租户切换失败 actor=%s from_tenant=%s target_tenant=%s reason=%s",
            user.id,
            user.tenant_id,
            requested,
            reason,
        )
        await _audit_tenant_switch(
            user, requested, success=False, reason=reason
        )
        raise HTTPException(status_code=403, detail="目标租户不存在或已禁用")
    logger.info(
        "管理员跨租户切换成功 actor=%s from_tenant=%s target_tenant=%s",
        user.id,
        user.tenant_id,
        tenant.id,
    )
    await _audit_tenant_switch(user, tenant.id, success=True)
    return tenant.id


async def _audit_tenant_switch(
    user: AuthUser, target: int, *, success: bool, reason: str = ""
) -> None:
    """把跨租户切换写入审计表，覆盖成功与失败。

    此时尚未 set_tenant_id，审计行需带租户上下文；显式用 actor 自身租户写完后恢复，
    审计记录的目标租户放 detail，便于按操作者租户检索。
    """
    token = tenant_id_var.set(user.tenant_id)
    try:
        await write_audit(
            actor_user_id=user.id,
            action="tenant.switch",
            resource_type="tenant",
            resource_id=str(target),
            detail={
                "from_tenant_id": user.tenant_id,
                "target_tenant_id": target,
                "success": success,
                "reason": reason,
            },
        )
    finally:
        tenant_id_var.reset(token)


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
