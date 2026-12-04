"""租户管理 API：平台管理员管理租户与成员。"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_platform_admin
from app.db import bypass_tenant_filter, get_db
from app.models.tenant import Tenant
from app.models.user import User
from app.services.observability.audit_service import write_audit
from app.services.platform.app_settings_service import ensure_default_settings
from app.services.platform.auth_service import AuthUser, hash_password
from app.services.tenant.tenant_context import tenant_session

router = APIRouter(tags=["tenants"])
logger = logging.getLogger(__name__)


class TenantOut(BaseModel):
    id: int
    name: str
    slug: str
    status: str
    user_count: int = 0

    model_config = {"from_attributes": True}


class TenantIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    slug: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    status: str = Field(default="active", pattern=r"^(active|disabled)$")


class MemberOut(BaseModel):
    id: int
    email: str
    display_name: str
    role: str
    status: str

    model_config = {"from_attributes": True}


class MemberIn(BaseModel):
    email: str = Field(min_length=1, max_length=256)
    display_name: str = Field(default="", max_length=128)
    password: str = Field(min_length=6, max_length=256)
    role: str = Field(default="developer", pattern=r"^(admin|developer|viewer)$")


def _to_out(row: Tenant, count: int = 0) -> TenantOut:
    return TenantOut(id=row.id, name=row.name, slug=row.slug, status=row.status, user_count=count)


@router.get("/tenants", response_model=list[TenantOut])
async def list_tenants(
    db: AsyncSession = Depends(get_db),
    _admin: AuthUser = Depends(require_platform_admin),
) -> list[TenantOut]:
    """列出全部租户及成员数（平台管理员）。"""
    with bypass_tenant_filter():
        rows = (await db.execute(select(Tenant).order_by(Tenant.id))).scalars().all()
        counts = dict(
            (
                await db.execute(
                    select(User.tenant_id, func.count(User.id)).group_by(User.tenant_id)
                )
            ).all()
        )
    return [_to_out(r, counts.get(r.id, 0)) for r in rows]


@router.post("/tenants", response_model=TenantOut)
async def create_tenant(
    body: TenantIn = Body(...),
    db: AsyncSession = Depends(get_db),
    admin: AuthUser = Depends(require_platform_admin),
) -> TenantOut:
    """新建租户。"""
    with bypass_tenant_filter():
        if await db.scalar(select(Tenant).where(Tenant.slug == body.slug)) is not None:
            logger.info("新建租户失败：slug 已存在 actor=%s slug=%s", admin.id, body.slug)
            raise HTTPException(status_code=409, detail="租户 slug 已存在")
        if await db.scalar(select(Tenant).where(Tenant.name == body.name)) is not None:
            logger.info("新建租户失败：名称已存在 actor=%s name=%s", admin.id, body.name)
            raise HTTPException(status_code=409, detail="租户名称已存在")
        row = Tenant(name=body.name, slug=body.slug, status=body.status)
        db.add(row)
        await db.commit()  # 先提交：下面的默认设置用独立会话写入，外键需要看到这条租户
        tenant_id = row.id
    # 新租户必须在自己的 tenant 上下文里初始化默认设置：当前请求上下文是平台
    # 管理员的租户，直接写会落错租户。用独立会话在新租户上下文中写入。
    async with tenant_session(tenant_id) as tenant_db:
        await ensure_default_settings(tenant_db)
    await write_audit(
        actor_user_id=admin.id,
        action="tenant.create",
        resource_type="tenant",
        resource_id=str(row.id),
        detail={"name": row.name, "slug": row.slug},
    )
    await db.commit()
    logger.info(
        "新建租户成功 actor=%s tenant_id=%s name=%s slug=%s status=%s",
        admin.id, row.id, row.name, row.slug, row.status,
    )
    return _to_out(row)


@router.patch("/tenants/{tenant_id}", response_model=TenantOut)
async def update_tenant(
    tenant_id: int = Path(ge=1),
    body: TenantIn = Body(...),
    db: AsyncSession = Depends(get_db),
    admin: AuthUser = Depends(require_platform_admin),
) -> TenantOut:
    """更新租户名称/状态（slug 不可改，避免破坏引用）。"""
    with bypass_tenant_filter():
        row = await db.get(Tenant, tenant_id)
        if row is None:
            logger.info("更新租户失败：租户不存在 actor=%s tenant_id=%s", admin.id, tenant_id)
            raise HTTPException(status_code=404, detail="租户不存在")
        dup = await db.scalar(select(Tenant).where(Tenant.name == body.name, Tenant.id != tenant_id))
        if dup is not None:
            logger.info("更新租户失败：名称已存在 actor=%s tenant_id=%s name=%s", admin.id, tenant_id, body.name)
            raise HTTPException(status_code=409, detail="租户名称已存在")
        row.name = body.name
        row.status = body.status
    await write_audit(
        actor_user_id=admin.id,
        action="tenant.update",
        resource_type="tenant",
        resource_id=str(tenant_id),
        detail={"status": body.status},
    )
    await db.commit()
    logger.info(
        "更新租户成功 actor=%s tenant_id=%s name=%s status=%s",
        admin.id, tenant_id, body.name, body.status,
    )
    return _to_out(row)


@router.get("/tenants/{tenant_id}/members", response_model=list[MemberOut])
async def list_members(
    tenant_id: int = Path(ge=1),
    db: AsyncSession = Depends(get_db),
    _admin: AuthUser = Depends(require_platform_admin),
) -> list[MemberOut]:
    """列出租户成员。"""
    with bypass_tenant_filter():
        rows = (
            await db.execute(select(User).where(User.tenant_id == tenant_id).order_by(User.id))
        ).scalars().all()
    return [
        MemberOut(id=u.id, email=u.email, display_name=u.display_name, role=u.role, status=u.status)
        for u in rows
    ]


@router.post("/tenants/{tenant_id}/members", response_model=MemberOut)
async def add_member(
    tenant_id: int = Path(ge=1),
    body: MemberIn = Body(...),
    db: AsyncSession = Depends(get_db),
    admin: AuthUser = Depends(require_platform_admin),
) -> MemberOut:
    """在租户下新建成员用户（邮箱全平台唯一）。"""
    with bypass_tenant_filter():
        if await db.get(Tenant, tenant_id) is None:
            logger.info("新增成员失败：租户不存在 actor=%s tenant_id=%s", admin.id, tenant_id)
            raise HTTPException(status_code=404, detail="租户不存在")
        if await db.scalar(select(User).where(User.email == body.email)) is not None:
            logger.info("新增成员失败：邮箱已存在 actor=%s tenant_id=%s email=%s", admin.id, tenant_id, body.email)
            raise HTTPException(status_code=409, detail="邮箱已存在")
        row = User(
            email=body.email,
            display_name=body.display_name or body.email.split("@")[0],
            password_hash=hash_password(body.password),
            role=body.role,
            status="active",
            tenant_id=tenant_id,
            is_platform_admin=False,
        )
        db.add(row)
        await db.flush()
    await write_audit(
        actor_user_id=admin.id,
        action="tenant.member_add",
        resource_type="tenant",
        resource_id=str(tenant_id),
        detail={"email": body.email, "role": body.role},
    )
    await db.commit()
    logger.info(
        "新增成员成功 actor=%s tenant_id=%s user_id=%s email=%s role=%s",
        admin.id, tenant_id, row.id, row.email, row.role,
    )
    return MemberOut(id=row.id, email=row.email, display_name=row.display_name, role=row.role, status=row.status)


@router.delete("/tenants/{tenant_id}/members/{user_id}")
async def remove_member(
    tenant_id: int = Path(ge=1),
    user_id: int = Path(ge=1),
    db: AsyncSession = Depends(get_db),
    admin: AuthUser = Depends(require_platform_admin),
) -> dict:
    """移除成员（禁用其账号，不删用户，保留审计追溯）。"""
    with bypass_tenant_filter():
        row = await db.scalar(select(User).where(User.id == user_id, User.tenant_id == tenant_id))
        if row is None:
            logger.info("移除成员失败：成员不存在 actor=%s tenant_id=%s user_id=%s", admin.id, tenant_id, user_id)
            raise HTTPException(status_code=404, detail="成员不存在")
        if row.id == admin.id:
            logger.info("移除成员失败：禁止禁用自己 actor=%s tenant_id=%s user_id=%s", admin.id, tenant_id, user_id)
            raise HTTPException(status_code=400, detail="不能禁用自己")
        row.status = "disabled"
    await write_audit(
        actor_user_id=admin.id,
        action="tenant.member_remove",
        resource_type="tenant",
        resource_id=str(tenant_id),
        detail={"user_id": user_id},
    )
    await db.commit()
    logger.info(
        "移除成员成功 actor=%s tenant_id=%s user_id=%s status=disabled",
        admin.id, tenant_id, user_id,
    )
    return {"ok": True}
