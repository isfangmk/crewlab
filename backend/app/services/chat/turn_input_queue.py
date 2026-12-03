"""对话输入队列：回答进行中发送的消息按会话缓冲，FIFO 消费。

取代旧 chat_queue.py，重写的两点根因：
- 旧「删除」先 XRANGE 扫描再用 pipeline 删，与出队 Lua 之间有竞态；现在所有写操作
  （入队/删除/改正文/标记插话/出队）收口到 Lua 原子执行。
- 旧改正文/标记插话在 Python 侧解码后手抄整条 payload，新增字段会丢；现在用
  Lua cjson 只改目标字段，其余字段原样保留。

插话语义不变：标记优先 + 打断当前回合 + 当前回合结束后优先出队起新回合。
三键结构保留（Stream 保序 / Hash 存载荷 / int Hash 存插话优先索引）。

key 约定（均经 tenant_key 加租户前缀）：
  chat:queue:{sid}       Stream，字段仅 iid
  chat:queue:data:{sid}  Hash，iid → JSON
  chat:queue:int:{sid}   Hash，iid → "1"（仅插话项）
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, cast

from app.redis import get_redis, tenant_key

logger = logging.getLogger(__name__)

# 队列 TTL（秒）：24h。回答中排队的消息是临时缓冲，长期不活跃自动回收。
_QUEUE_TTL = 24 * 3600

# 入队：HSET 载荷 + XADD 保序 + 续 TTL 一步完成（旧实现分两次 pipeline，中途失败留孤儿 Hash）。
_ENQUEUE_LUA = """
local order, data = KEYS[1], KEYS[2]
local ttl, iid, raw = tonumber(ARGV[1]), ARGV[2], ARGV[3]
redis.call('HSET', data, iid, raw)
redis.call('XADD', order, '*', 'iid', iid)
redis.call('EXPIRE', order, ttl)
redis.call('EXPIRE', data, ttl)
return redis.call('XLEN', order)
"""

# 删除：XRANGE 找 iid 对应 stream_id + XDEL + 两 Hash 删字段 + 续 TTL，全程原子。
_DELETE_LUA = """
local order, data, ints = KEYS[1], KEYS[2], KEYS[3]
local ttl, iid = tonumber(ARGV[1]), ARGV[2]
local rows = redis.call('XRANGE', order, '-', '+')
local sid = nil
for _, row in ipairs(rows) do
    if row[2][2] == iid then sid = row[1]; break end
end
if not sid then return 0 end
redis.call('XDEL', order, sid)
redis.call('HDEL', data, iid)
redis.call('HDEL', ints, iid)
redis.call('EXPIRE', order, ttl)
redis.call('EXPIRE', data, ttl)
redis.call('EXPIRE', ints, ttl)
return 1
"""

# 改正文 / 标记插话共用一个原子补丁：cjson 只改目标字段，不重抄整条 payload。
_PATCH_LUA = """
local data, ints = KEYS[1], KEYS[2]
local ttl, iid, field, value = tonumber(ARGV[1]), ARGV[2], ARGV[3], ARGV[4]
local raw = redis.call('HGET', data, iid)
if not raw then return 0 end
local obj = cjson.decode(raw)
if field == 'content' then
    obj.content = value
elseif field == 'interrupt' then
    if value == '1' then
        obj.interrupt = true
        redis.call('HSET', ints, iid, '1')
    else
        obj.interrupt = false
        redis.call('HDEL', ints, iid)
    end
end
redis.call('HSET', data, iid, cjson.encode(obj))
redis.call('EXPIRE', data, ttl)
redis.call('EXPIRE', ints, ttl)
return 1
"""

# 出队：优先取插话标记项，否则第一条；Stream XDEL + Hash HDEL + 续 TTL 原子完成。
# 返回扁平数组 {stream_id, remaining, iid, 'json', raw_json}；空队列返回 nil。
_DEQUEUE_LUA = """
local order, data, ints = KEYS[1], KEYS[2], KEYS[3]
local ttl = tonumber(ARGV[1])
local entries = redis.call('XRANGE', order, '-', '+')
if #entries == 0 then
    redis.call('EXPIRE', order, ttl)
    redis.call('EXPIRE', data, ttl)
    redis.call('EXPIRE', ints, ttl)
    return nil
end
local chosen = 1
for i, entry in ipairs(entries) do
    local iid = entry[2][2]
    if redis.call('HGET', ints, iid) == '1' then
        chosen = i
        break
    end
end
local stream_id = entries[chosen][1]
local iid = entries[chosen][2][2]
local raw = redis.call('HGET', data, iid)
redis.call('XDEL', order, stream_id)
redis.call('HDEL', data, iid)
redis.call('HDEL', ints, iid)
redis.call('EXPIRE', order, ttl)
redis.call('EXPIRE', data, ttl)
redis.call('EXPIRE', ints, ttl)
local remaining = redis.call('XLEN', order)
local result = {stream_id, remaining, iid}
if raw then
    table.insert(result, 'json')
    table.insert(result, raw)
end
return result
"""


def _order_key(session_id: str) -> str:
    return tenant_key("chat:queue", session_id)


def _data_key(session_id: str) -> str:
    return tenant_key("chat:queue:data", session_id)


def _int_key(session_id: str) -> str:
    return tenant_key("chat:queue:int", session_id)


@dataclass(frozen=True)
class QueueItem:
    """一条队列消息；item_id 是入队时生成的 UUID，created_at 为 ISO 字符串。"""

    item_id: str
    content: str
    position: int
    created_at: str
    provider: str | None
    model: str | None
    thinking_enabled: bool
    web_search_enabled: bool
    attachment_ids: list[str]
    mentions: list[dict[str, Any]]
    owner_uid: int | None
    interrupt: bool = False
    # 内部消息（如协作完成汇总）用非 message 的 kind 落库，不污染用户气泡。
    message_kind: str = "message"
    # 队列来源：普通排队消息为 "queue"（前端据此 attach），协作汇总为 "collab_summary"。
    source: str = "queue"


def _encode_item(item_id: str, payload: dict[str, Any]) -> str:
    """把一条队列项序列化成 JSON 存 Hash；复杂字段原样保留。"""
    return json.dumps({"item_id": item_id, **payload}, ensure_ascii=False)


def _decode_item(stored: str, position: int) -> QueueItem | None:
    """Hash JSON 还原成 QueueItem；容错损坏字段，不因脏数据中断消费链。"""
    try:
        raw = json.loads(stored)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(raw, dict):
        return None

    def opt(key: str) -> str | None:
        value = raw.get(key, "")
        return value if isinstance(value, str) and value else None

    def json_list(key: str) -> list[Any]:
        value = raw.get(key, [])
        return value if isinstance(value, list) else []

    owner_raw = raw.get("owner_uid")
    try:
        owner_uid = int(owner_raw) if owner_raw not in (None, "") else None
    except (ValueError, TypeError):
        owner_uid = None

    return QueueItem(
        item_id=str(raw.get("item_id", "")),
        content=str(raw.get("content", "")),
        position=position,
        created_at=str(raw.get("created_at", "")),
        provider=opt("provider"),
        model=opt("model"),
        thinking_enabled=bool(raw.get("thinking_enabled")),
        web_search_enabled=bool(raw.get("web_search_enabled")),
        attachment_ids=[str(x) for x in json_list("attachment_ids")],
        mentions=[cast(dict[str, Any], x) for x in json_list("mentions") if isinstance(x, dict)],
        owner_uid=owner_uid,
        interrupt=bool(raw.get("interrupt")),
        message_kind=str(raw.get("message_kind", "message") or "message"),
        source=str(raw.get("source", "queue") or "queue"),
    )


async def total(session_id: str) -> int:
    """队列剩余条数；顺带续 TTL。供通知 payload.total 使用。"""
    redis = get_redis()
    count = await cast(Awaitable[int], redis.xlen(_order_key(session_id)))
    await cast(
        Awaitable[Any],
        redis.eval(
            "redis.call('EXPIRE', KEYS[1], ARGV[1]); "
            "redis.call('EXPIRE', KEYS[2], ARGV[1]); "
            "redis.call('EXPIRE', KEYS[3], ARGV[1])",
            3,
            _order_key(session_id),
            _data_key(session_id),
            _int_key(session_id),
            str(_QUEUE_TTL),
        ),
    )
    return count


async def enqueue(
    session_id: str,
    *,
    content: str,
    provider: str | None,
    model: str | None,
    thinking_enabled: bool,
    web_search_enabled: bool,
    attachment_ids: list[str],
    mentions: list[dict[str, Any]],
    owner_uid: int | None,
    message_kind: str = "message",
    source: str = "queue",
) -> tuple[str, int]:
    """入队一条消息，返回 (item_id, position)；position 为入队后队列长度。"""
    redis = get_redis()
    item_id = uuid.uuid4().hex
    payload: dict[str, Any] = {
        "content": content,
        "provider": provider or "",
        "model": model or "",
        "thinking_enabled": thinking_enabled,
        "web_search_enabled": web_search_enabled,
        "attachment_ids": attachment_ids,
        "mentions": mentions,
        "owner_uid": owner_uid,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "interrupt": False,
        "message_kind": message_kind,
        "source": source,
    }
    position = await cast(
        Awaitable[int],
        redis.eval(
            _ENQUEUE_LUA,
            2,
            _order_key(session_id),
            _data_key(session_id),
            str(_QUEUE_TTL),
            item_id,
            _encode_item(item_id, payload),
        ),
    )
    logger.info("消息入队 session_id=%s item_id=%s position=%s", session_id, item_id, position)
    return item_id, int(position)


async def list_items(session_id: str) -> list[QueueItem]:
    """按入队顺序列出全部消息；position 为 1 起的下标。"""
    redis = get_redis()
    rows = await cast(Awaitable[list[Any]], redis.xrange(_order_key(session_id), min="-", max="+"))
    iids = [fields.get("iid", "") for _, fields in rows]
    stored = (
        await cast(Awaitable[list[Any]], redis.hmget(_data_key(session_id), *iids))
        if iids
        else []
    )
    items: list[QueueItem] = []
    for position, raw in enumerate(stored, start=1):
        if raw is None:
            continue
        decoded = _decode_item(raw, position) if isinstance(raw, str) else None
        if decoded is not None:
            items.append(decoded)
    await total(session_id)  # 续 TTL
    logger.info("队列列表 session_id=%s total=%s", session_id, len(items))
    return items


async def delete(session_id: str, item_id: str) -> bool:
    """按 item_id 原子删除一条；返回是否删到了。"""
    redis = get_redis()
    removed = await cast(
        Awaitable[int],
        redis.eval(
            _DELETE_LUA,
            3,
            _order_key(session_id),
            _data_key(session_id),
            _int_key(session_id),
            str(_QUEUE_TTL),
            item_id,
        ),
    )
    logger.info("队列项删除 session_id=%s item_id=%s removed=%s", session_id, item_id, removed)
    return bool(removed)


async def update_content(session_id: str, item_id: str, content: str) -> bool:
    """原地改队列项正文：原子改 JSON 单字段，Stream 顺序与其余字段不变。"""
    redis = get_redis()
    changed = await cast(
        Awaitable[int],
        redis.eval(
            _PATCH_LUA,
            2,
            _data_key(session_id),
            _int_key(session_id),
            str(_QUEUE_TTL),
            item_id,
            "content",
            content,
        ),
    )
    logger.info("队列项改正文 session_id=%s item_id=%s changed=%s", session_id, item_id, changed)
    return bool(changed)


async def mark_interrupt(session_id: str, item_id: str, value: bool = True) -> bool:
    """标记/取消队列项插话：原子改 JSON 单字段 + 优先索引，位置不变。"""
    redis = get_redis()
    changed = await cast(
        Awaitable[int],
        redis.eval(
            _PATCH_LUA,
            2,
            _data_key(session_id),
            _int_key(session_id),
            str(_QUEUE_TTL),
            item_id,
            "interrupt",
            "1" if value else "0",
        ),
    )
    logger.info("队列项插话标记 session_id=%s item_id=%s value=%s", session_id, item_id, value)
    return bool(changed)


async def dequeue(session_id: str) -> QueueItem | None:
    """原子出队第一条（优先插话项）；队列空返回 None。"""
    redis = get_redis()
    raw = await cast(
        Awaitable[Any],
        redis.eval(
            _DEQUEUE_LUA,
            3,
            _order_key(session_id),
            _data_key(session_id),
            _int_key(session_id),
            str(_QUEUE_TTL),
        ),
    )
    if not raw:
        return None
    # Lua 返回扁平数组 1-based：{stream_id, remaining, iid, 'json', raw_json}
    # redis-py 转 0-based：raw[3]='json' 标记，raw[4] 才是正文 JSON
    item = _decode_item(raw[4], 1) if len(raw) > 4 else None
    if item is None:
        return None
    logger.info(
        "队列出队 session_id=%s item_id=%s interrupt=%s", session_id, item.item_id, item.interrupt
    )
    return item
