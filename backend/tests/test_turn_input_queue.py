"""对话输入队列：真 Redis 验证 FIFO、原子出队、插话优先、改正文不丢字段。

全部走真实 Redis（conftest 的 autouse fixture 完成 connect），不 mock。
测试数据用专属 session_id 前缀，结束清理，不污染用户数据。
"""

from __future__ import annotations

import uuid

import pytest

from app.redis import get_redis
from app.services.chat import turn_input_queue as q


def _sid() -> str:
    return f"test-tiq-{uuid.uuid4().hex[:10]}"


async def _cleanup(session_id: str) -> None:
    redis = get_redis()
    await redis.delete(
        q._order_key(session_id),
        q._data_key(session_id),
        q._int_key(session_id),
    )


def _enqueue_args(content: str) -> dict:
    return {
        "content": content,
        "provider": "p",
        "model": "m",
        "thinking_enabled": True,
        "web_search_enabled": False,
        "attachment_ids": ["att-1"],
        "mentions": [{"id": "u1"}],
        "owner_uid": 42,
    }


@pytest.mark.asyncio
async def test_fifo_order() -> None:
    """按入队顺序出队。"""
    session_id = _sid()
    try:
        ids = []
        for i in range(3):
            item_id, pos = await q.enqueue(session_id, **_enqueue_args(f"msg-{i}"))
            ids.append(item_id)
            assert pos == i + 1

        items = await q.list_items(session_id)
        assert [it.item_id for it in items] == ids

        for i in range(3):
            item = await q.dequeue(session_id)
            assert item is not None
            assert item.content == f"msg-{i}"
            assert item.attachment_ids == ["att-1"]
            assert item.mentions == [{"id": "u1"}]
        assert await q.dequeue(session_id) is None
    finally:
        await _cleanup(session_id)


@pytest.mark.asyncio
async def test_interject_takes_priority() -> None:
    """标记插话的项优先出队，其余保持 FIFO。"""
    session_id = _sid()
    try:
        _, _ = await q.enqueue(session_id, **_enqueue_args("first"))
        interject_id, _ = await q.enqueue(session_id, **_enqueue_args("urgent"))
        _, _ = await q.enqueue(session_id, **_enqueue_args("last"))

        assert await q.mark_interrupt(session_id, interject_id, True)
        items = await q.list_items(session_id)
        assert next(it for it in items if it.item_id == interject_id).interrupt is True

        first = await q.dequeue(session_id)
        assert first is not None and first.content == "urgent"
        second = await q.dequeue(session_id)
        assert second is not None and second.content == "first"
        third = await q.dequeue(session_id)
        assert third is not None and third.content == "last"
    finally:
        await _cleanup(session_id)


@pytest.mark.asyncio
async def test_update_content_keeps_all_fields() -> None:
    """改正文只动 content，其余字段不丢。"""
    session_id = _sid()
    try:
        item_id, _ = await q.enqueue(session_id, **_enqueue_args("before"))
        assert await q.update_content(session_id, item_id, "after")

        item = await q.dequeue(session_id)
        assert item is not None
        assert item.content == "after"
        assert item.provider == "p"
        assert item.model == "m"
        assert item.thinking_enabled is True
        assert item.attachment_ids == ["att-1"]
        assert item.mentions == [{"id": "u1"}]
        assert item.owner_uid == 42
    finally:
        await _cleanup(session_id)


@pytest.mark.asyncio
async def test_delete_is_atomic_and_exact() -> None:
    """删除指定项，不影响其他项的顺序与内容。"""
    session_id = _sid()
    try:
        a, _ = await q.enqueue(session_id, **_enqueue_args("a"))
        b, _ = await q.enqueue(session_id, **_enqueue_args("b"))
        c, _ = await q.enqueue(session_id, **_enqueue_args("c"))

        assert await q.delete(session_id, b)
        assert not await q.delete(session_id, b)  # 重复删返回 False
        assert [it.item_id for it in await q.list_items(session_id)] == [a, c]

        assert (await q.dequeue(session_id)).content == "a"
        assert (await q.dequeue(session_id)).content == "c"
    finally:
        await _cleanup(session_id)
