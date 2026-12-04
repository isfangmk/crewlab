"""多租户隔离专项测试。

验证三道防线：
1. DB 层 do_orm_execute 强制过滤：A 租户会话里查不到 B 租户的行，连 db.get 也过滤。
2. 写入自动打标：在无显式 tenant_id 时按 ContextVar 落到当前租户。
3. 共享资源 key 隔离：tenant_key / 向量 namespace 带租户前缀。

测试自建专属租户（itest_ 前缀）与会话/记忆行，不污染用户数据。
跨租户隔离必须有两个不同租户才能验证，这是本文件的固有需要；
自建租户由 conftest 白名单清理按本次新增租户 id 精确删除，绝不触碰真实租户。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select

from app.db import SessionLocal, bypass_tenant_filter
from app.models.chat import ChatSession
from app.models.memory import MemoryItem
from app.models.tenant import Tenant
from app.request_context import require_tenant_id, set_tenant_id, tenant_id_var
from tests.conftest import TEST_TENANT_ID


@pytest.fixture
async def two_tenants():
    """建两个专属租户，返回 (tid_a, tid_b)。"""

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
    yield ids[0], ids[1]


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


async def test_db_filter_aggregate_count(two_tenants) -> None:
    """聚合计数与行集必须同口径：select_from 聚合也按租户过滤。

    `select(func.count()).select_from(Entity)` 的实体只在 FROM 侧，
    漏掉它会让分页总数跨租户虚高，行数与 total 对不上。
    """

    tid_a, tid_b = two_tenants
    for tag, tid in (("A", tid_a), ("B", tid_b)):
        token = _set(tid)
        try:
            async with SessionLocal() as db:
                db.add(MemoryItem(id=f"it{uuid.uuid4().hex[:30]}", content=f"{tag} 的记忆"))
                await db.commit()
        finally:
            tenant_id_var.reset(token)

    token = _set(tid_a)
    try:
        async with SessionLocal() as db:
            count = await db.scalar(select(func.count()).select_from(MemoryItem))
            rows = (await db.scalars(select(MemoryItem).limit(50))).all()
            assert count == len(rows) == 1, "count 必须与行集同一租户口径"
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

    # 用固定测试租户验证 key 前缀，避免硬编码非测试租户 id。
    token = _set(TEST_TENANT_ID)
    try:
        assert tenant_key("notify", "7") == f"t{TEST_TENANT_ID}:notify:7"
        assert tenant_key("evt", "wf", "abc") == f"t{TEST_TENANT_ID}:evt:wf:abc"
        assert _TenantScopedVectorStore._ns(KNOWLEDGE_NAMESPACE) == f"t{TEST_TENANT_ID}:{KNOWLEDGE_NAMESPACE}"
    finally:
        tenant_id_var.reset(token)

    # 无上下文回退全局前缀
    token = _set(None)
    try:
        assert tenant_key("notify", "7") == "g:notify:7"
    finally:
        tenant_id_var.reset(token)
