"""多租户隔离专项测试（真 DB，禁 mock）。

验证三道防线：
1. DB 层 do_orm_execute 强制过滤：A 租户会话里查不到 B 租户的行，连 db.get 也过滤。
2. 写入自动打标：在无显式 tenant_id 时按 ContextVar 落到当前租户。
3. 共享资源 key 隔离：tenant_key / 向量 namespace 带租户前缀。

测试自建专属租户（slug 前缀 itest_）与会话/记忆行，结束后全部清理，不污染用户数据。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import delete, select

from app.db import SessionLocal, bypass_tenant_filter
from app.models.chat import ChatSession
from app.models.memory import MemoryItem
from app.models.tenant import Tenant
from app.request_context import require_tenant_id, set_tenant_id, tenant_id_var


@pytest.fixture
async def two_tenants():
    """建两个专属租户，返回 (tid_a, tid_b)；结束清理租户及其下测试数据。"""

    suffix = uuid.uuid4().hex[:8]
    ids: list[int] = []
    async with SessionLocal() as db:
        with bypass_tenant_filter():
            a = Tenant(name=f"itest-A-{suffix}", slug=f"itest_a_{suffix}", status="active")
            b = Tenant(name=f"itest-B-{suffix}", slug=f"itest_b_{suffix}", status="active")
            db.add_all([a, b])
            await db.flush()
            ids = [a.id, b.id]
        await db.commit()
    try:
        yield ids[0], ids[1]
    finally:
        async with SessionLocal() as db:
            with bypass_tenant_filter():
                for tid in ids:
                    await db.execute(delete(ChatSession).where(ChatSession.tenant_id == tid))
                    await db.execute(delete(MemoryItem).where(MemoryItem.tenant_id == tid))
                    await db.execute(delete(Tenant).where(Tenant.id == tid))
            await db.commit()


def _set(tid: int):
    return set_tenant_id(tid)


async def test_db_filter_select_and_get(two_tenants) -> None:
    """A 上下文写入的行在 B 上下文用 select / get 都查不到。"""

    tid_a, tid_b = two_tenants
    sid = f"it{uuid.uuid4().hex[:30]}"
    mid = f"it{uuid.uuid4().hex[:30]}"

    # A 上下文写入（tenant_id 由 ContextVar 自动打标）
    token = _set(tid_a)
    try:
        async with SessionLocal() as db:
            db.add(ChatSession(id=sid, title="A 的会话", provider="p", model="m", adk_user_id="u"))
            db.add(MemoryItem(id=mid, content="A 的记忆"))
            await db.commit()
            assert require_tenant_id() == tid_a
    finally:
        tenant_id_var.reset(token)

    # B 上下文：select 与 get 都应拿不到 A 的数据
    token = _set(tid_b)
    try:
        async with SessionLocal() as db:
            row = await db.scalar(select(ChatSession).where(ChatSession.id == sid))
            assert row is None, "跨租户 select 必须被过滤"
            got = await db.get(ChatSession, sid)
            assert got is None, "跨租户 get 必须被过滤"
            mem = await db.scalar(select(MemoryItem).where(MemoryItem.id == mid))
            assert mem is None, "跨租户记忆必须被过滤"
    finally:
        tenant_id_var.reset(token)

    # A 上下文自己能查到
    token = _set(tid_a)
    try:
        async with SessionLocal() as db:
            assert await db.get(ChatSession, sid) is not None
    finally:
        tenant_id_var.reset(token)


async def test_write_auto_stamped_by_context(two_tenants) -> None:
    """写入不显式给 tenant_id 时，自动落到当前 ContextVar 的租户。"""

    tid_a, _ = two_tenants
    sid = f"it{uuid.uuid4().hex[:30]}"
    token = _set(tid_a)
    try:
        async with SessionLocal() as db:
            db.add(ChatSession(id=sid, title="自动打标", provider="p", model="m", adk_user_id="u"))
            await db.commit()
    finally:
        tenant_id_var.reset(token)

    # 绕过过滤核对落库的 tenant_id
    async with SessionLocal() as db:
        with bypass_tenant_filter():
            row = await db.get(ChatSession, sid)
            assert row is not None and row.tenant_id == tid_a


def test_tenant_key_and_vector_namespace() -> None:
    """共享资源 key / 向量 namespace 带租户前缀。"""

    from app.redis import tenant_key
    from app.vector_store import KNOWLEDGE_NAMESPACE, _TenantScopedVectorStore

    token = _set(42)
    try:
        assert tenant_key("notify", "7") == "t42:notify:7"
        assert tenant_key("evt", "wf", "abc") == "t42:evt:wf:abc"
        assert _TenantScopedVectorStore._ns(KNOWLEDGE_NAMESPACE) == f"t42:{KNOWLEDGE_NAMESPACE}"
    finally:
        tenant_id_var.reset(token)

    # 无上下文回退全局前缀
    token = _set(None)
    try:
        assert tenant_key("notify", "7") == "g:notify:7"
    finally:
        tenant_id_var.reset(token)
