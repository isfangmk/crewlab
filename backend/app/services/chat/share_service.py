"""会话只读分享令牌。"""

from __future__ import annotations

import logging
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import bypass_tenant_filter
from app.models.chat import ChatSession
from app.models.share import ShareToken
from app.request_context import set_tenant_id
from app.services.platform.auth_service import hash_token

logger = logging.getLogger(__name__)


async def create_share(
    db: AsyncSession,
    *,
    session_id: str,
    created_by: int,
    expires_in_hours: int,
) -> tuple[str, ShareToken]:
    if session_id == "":
        raise ValueError("session_id 不能为空")
    if expires_in_hours < 1:
        raise ValueError("expires_in_hours 必须 >= 1")
    raw = secrets.token_urlsafe(24)
    row = ShareToken(
        session_id=session_id,
        token_hash=hash_token(raw),
        created_by=created_by,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=expires_in_hours),
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    logger.info(
        "创建分享 session_id=%s expires_at=%s by=%s",
        session_id,
        row.expires_at.isoformat(),
        created_by,
    )
    return raw, row


async def resolve_share(db: AsyncSession, raw_token: str) -> tuple[str, int]:
    """解析公开分享令牌并确立租户上下文，返回 (session_id, tenant_id)。

    令牌哈希全局唯一、无登录态，必须在 bypass 下按 token 查 ShareToken，
    再由其 session 反查所属租户，显式 set_tenant_id 后才能读会话内容。
    端点负责在 finally 中 reset 返回的 token，避免污染连接池后续请求。
    """
    if raw_token == "":
        raise LookupError("分享令牌无效")
    with bypass_tenant_filter():
        row = await db.scalar(
            select(ShareToken).where(ShareToken.token_hash == hash_token(raw_token))
        )
    if row is None:
        logger.warning("分享访问失败：令牌无效")
        raise LookupError("分享令牌无效")
    if row.expires_at < datetime.now(timezone.utc):
        logger.warning("分享访问失败：令牌已过期 session_id=%s", row.session_id)
        raise LookupError("分享令牌已过期")

    # 会话本身按全局 token 解析出的 session_id 精确定位；反查其租户后显式设上下文。
    with bypass_tenant_filter():
        session = await db.get(ChatSession, row.session_id)
    if session is None:
        logger.warning("分享访问失败：会话不存在 session_id=%s", row.session_id)
        raise LookupError("分享会话不存在")
    tenant_token = set_tenant_id(session.tenant_id)
    logger.info(
        "分享访问成功 session_id=%s tenant_id=%s",
        session.id,
        session.tenant_id,
    )
    return session.id, session.tenant_id
