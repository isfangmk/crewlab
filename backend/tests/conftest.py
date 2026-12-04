"""测试公共夹具：读 .env、登录拿 Bearer、真实 DB 种子与差集清理。

铁律：测试走真实实现，禁止 mock、禁止打桩执行缝、禁止假返回值冒充模型输出。
需要模型的测试一律走真实 LLM（缺配置则跳过或如实失败，不得偷偷打桩）。
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncGenerator, Generator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]

# 专用测试租户：直连 DB 的测试统一在它下面造数据，与真实业务租户隔离。
TEST_TENANT_ID = 90000001
TEST_ADMIN_EMAIL = "test-seed@local"

# 删除顺序：子表先于父表。未列出的表按主键快照顺序追加在后面。
# 列出的是有外键依赖的核心表；其余表无外键或依赖这些表。
_DELETE_ORDER = [
    "observation_tool_calls",
    "observation_turns",
    "approval_rules",
    "approvals",
    "artifacts",
    "chat_attachments",
    "chat_messages",
    "share_tokens",
    "collaboration_members",
    "plan_items",
    "workflow_node_runs",
    "workflow_runs",
    "workflow_versions",
    "workflows",
    "trigger_runs",
    "trigger_rules",
    "mcp_oauth_tokens",
    "mcp_oauth_states",
    "mcp_servers",
    "mcp_tool_embeddings",
    "knowledge_chunks",
    "knowledge_docs",
    "knowledge_sources",
    "memory_items",
    "vector_items",
    "user_agent_versions",
    "user_agents",
    "user_skill_versions",
    "user_skills",
    "secret_credentials",
    "published_channels",
    "chat_sessions",
    "users",
    "audit_logs",
    "sandbox_executions",
    "events",
    "sessions",
    "adk_internal_metadata",
    "user_states",
    "app_states",
    "api_tokens",
    "app_settings",
    "llm_providers",
]


def _pk_sql(table: str, columns: list[str]) -> str:
    """构造主键选择表达式，兼容复合主键。"""

    if len(columns) == 1:
        # 表名/列名来自 information_schema，非外部输入
        return f"SELECT {columns[0]}::text FROM {table}"  # noqa: S608
    # PG 标准字符串不解释 \x 转义，必须用 E'' 扩展串才能产出真 0x1F 分隔符，
    # 否则与 Python 的 "\x1f" split 不一致，复合主键切不开导致缺 bind 参数。
    # NULL 列用哨兵占位，保证段数与列数一致；_pk_where 同步用 coalesce 匹配。
    sentinel = "_PK_NULL_"
    parts = ", ".join(f"coalesce({c}::text, '{sentinel}')" for c in columns)
    return f"SELECT concat_ws(E'\\x1f', {parts}) FROM {table}"  # noqa: S608


def _pk_where(table: str, columns: list[str]) -> str:
    """构造按主键删除的 WHERE 条件，参数名 pk0/pk1...。"""

    sentinel = "_PK_NULL_"
    parts = " AND ".join(
        f"coalesce({c}::text, '{sentinel}') = :pk{i}" for i, c in enumerate(columns)
    )
    return f"DELETE FROM {table} WHERE {parts}"  # noqa: S608


async def _primary_keys(db: AsyncSession) -> dict[str, list[str]]:
    """读取当前 schema 各表主键列。"""

    rows = (
        await db.execute(
            text(
                """
                SELECT tc.table_name, kcu.column_name
                FROM information_schema.table_constraints tc
                JOIN information_schema.key_column_usage kcu
                  ON tc.constraint_name = kcu.constraint_name
                 AND tc.table_schema = kcu.table_schema
                WHERE tc.constraint_type = 'PRIMARY KEY'
                  AND tc.table_schema = current_schema()
                ORDER BY tc.table_name, kcu.ordinal_position
                """
            )
        )
    ).all()
    pks: dict[str, list[str]] = {}
    for table, column in rows:
        pks.setdefault(table, []).append(column)
    return pks


async def _tenant_id_columns(db: AsyncSession) -> set[str]:
    """返回所有带 tenant_id 列的表名。"""

    rows = (
        await db.execute(
            text(
                """
                SELECT table_name FROM information_schema.columns
                WHERE table_schema = current_schema() AND column_name = 'tenant_id'
                """
            )
        )
    ).scalars().all()
    return set(rows)


async def _snapshot(db: AsyncSession) -> dict[str, set[str]]:
    """快照各表现有主键 + 现有租户 id（测试前基线）。"""

    pks = await _primary_keys(db)
    out: dict[str, set[str]] = {}
    for table, columns in pks.items():
        out[table] = set((await db.execute(text(_pk_sql(table, columns)))).scalars().all())
    return out


async def _cleanup_new_rows(
    db: AsyncSession, before: dict[str, set[str]]
) -> int:
    """删除本次测试新增且归属测试租户的行，返回删除行数。

    只删两类数据，绝不碰真实租户：
    - 带 tenant_id 的表：tenant_id 属于可清理白名单（固定测试租户 + 本次测试自建租户）；
    - 全局 tenants 表：仅本次测试新建的租户行（快照差集）。
    无 tenant_id 的 ADK 内部表通过 user_id / namespace 前缀判定归属，仅删测试租户相关行。
    """

    pks = await _primary_keys(db)
    tid_columns = await _tenant_id_columns(db)

    # 本次测试新建的租户 id：tenants 主键差集。它们与固定测试租户一起构成白名单。
    tenant_pk = pks.get("tenants", ["id"])
    tenants_now = set(
        (await db.execute(text(_pk_sql("tenants", tenant_pk)))).scalars().all()
    )
    new_tenants = tenants_now - before.get("tenants", set())
    # 主键为整数字符串的租户 id（转换失败说明不是测试自建的数字 id，跳过）。
    new_tenant_ids: set[int] = set()
    for key in new_tenants:
        try:
            new_tenant_ids.add(int(key))
        except ValueError:
            continue
    allowed_tids = new_tenant_ids | {TEST_TENANT_ID}

    ordered = [t for t in _DELETE_ORDER if t in pks] + [t for t in pks if t not in _DELETE_ORDER]
    deleted = 0
    for table in ordered:
        columns = pks[table]
        current = set((await db.execute(text(_pk_sql(table, columns)))).scalars().all())
        added = current - before.get(table, set())
        if not added:
            continue

        # 判断每行归属：构造 主键 -> tenant_id / 归属标识 的映射，仅删白名单内行。
        if table in tid_columns:
            # 带 tenant_id 的表：逐行取 tenant_id，只删白名单内的。
            select_tid = text(
                f"SELECT {', '.join(columns)}::text, tenant_id::text FROM {table}"  # noqa: S608
            )
            tid_by_pk: dict[tuple[str, ...], str] = {}
            for row in await db.execute(select_tid):
                key_parts = tuple(str(v) for v in row[:-1])
                tid_by_pk[key_parts] = str(row[-1])
            for key in added:
                values = tuple(key.split("\x1f"))
                if tid_by_pk.get(values) not in {str(t) for t in allowed_tids}:
                    continue
                if await _delete_by_pk(db, table, columns, values):
                    deleted += 1
        elif table == "tenants":
            # 全局表：只删本次测试新建的租户行。
            for key in added:
                values = tuple(key.split("\x1f"))
                if key not in new_tenants:
                    continue
                if await _delete_by_pk(db, table, columns, values):
                    deleted += 1
        elif table == "api_tokens":
            # 通过 user_id 关联 users.tenant_id：只删归属白名单用户的 token。
            select_uid = text(
                f"SELECT {', '.join(columns)}::text, user_id::text FROM {table}"  # noqa: S608
            )
            uid_by_pk: dict[tuple[str, ...], str] = {}
            for row in await db.execute(select_uid):
                uid_by_pk[tuple(str(v) for v in row[:-1])] = str(row[-1])
            allowed_uids = await _user_ids_in_tenants(db, allowed_tids)
            for key in added:
                values = tuple(key.split("\x1f"))
                if uid_by_pk.get(values) not in allowed_uids:
                    continue
                if await _delete_by_pk(db, table, columns, values):
                    deleted += 1
        elif table in {"sessions", "events", "user_states"}:
            # ADK 内部表：user_id 是字符串，仅删归属白名单测试用户的行。
            # app_states / adk_internal_metadata 是全局配置（无 user_id），不删。
            deleted += await _cleanup_adk_table(db, table, columns, added, allowed_tids)
        elif table == "vector_items":
            # namespace 形如 t<tenant_id>:xxx 或 knowledge_chunks（全局）。
            # 只删带测试租户前缀的 namespace，全局 namespace 由 knowledge_chunks 级联清理。
            select_ns = text(
                f"SELECT {', '.join(columns)}::text, namespace::text FROM {table}"  # noqa: S608
            )
            ns_by_pk: dict[tuple[str, ...], str] = {}
            for row in await db.execute(select_ns):
                ns_by_pk[tuple(str(v) for v in row[:-1])] = str(row[-1])
            for key in added:
                values = tuple(key.split("\x1f"))
                ns = ns_by_pk.get(values, "")
                if not any(ns.startswith(f"t{t}:") for t in allowed_tids):
                    continue
                if await _delete_by_pk(db, table, columns, values):
                    deleted += 1
        # approval_rules 等无 tenant_id 的全局配置表：属系统配置，非测试造数，跳过不删。
    await db.commit()
    return deleted


async def _delete_by_pk(
    db: AsyncSession, table: str, columns: list[str], values: tuple[str, ...]
) -> bool:
    """按主键删一行，返回是否删除成功。"""

    stmt = text(_pk_where(table, columns))
    params: dict[str, Any] = {f"pk{i}": v for i, v in enumerate(values)}
    await db.execute(stmt, params)
    return True


async def _user_ids_in_tenants(db: AsyncSession, tenant_ids: set[int]) -> set[str]:
    """返回属于指定租户的用户 id 字符串集合。"""

    rows = (
        await db.execute(
            text("SELECT id::text FROM users WHERE tenant_id = ANY(:tids)").bindparams(
                **{"tids": list(tenant_ids)}
            )
        )
    ).scalars().all()
    return set(rows)


async def _cleanup_adk_table(
    db: AsyncSession,
    table: str,
    columns: list[str],
    added: set[str],
    allowed_tids: set[int],
) -> int:
    """ADK 内部表清理：只删归属测试租户用户 / 测试会话的行，返回删除行数。"""

    allowed_uids = await _user_ids_in_tenants(db, allowed_tids)
    # user_id 列：数字字符串直接比对；带前缀的系统账号（channel:/trigger:/fork-）跳过。
    has_uid = "user_id" in columns
    deleted = 0
    for key in added:
        values = tuple(key.split("\x1f"))
        uid = values[columns.index("user_id")] if has_uid else ""
        # 数字 user_id 属于白名单用户才删；系统账号由对应业务表清理，不在这里动。
        if uid.isdigit() and uid in allowed_uids:
            if await _delete_by_pk(db, table, columns, values):
                deleted += 1
    return deleted


@pytest.fixture(scope="session", autouse=True)
async def _ensure_test_seed() -> AsyncGenerator[None, None]:
    """会话级：用真实 DB 确保专用测试租户与测试管理员存在。

    生产 lifespan 不再内置测试租户/管理员硬编码；测试夹具在此补等价 seed：
    - 全局 tenants 表确保 id=90000001 的测试租户（bypass 过滤绕过租户上下文）；
    - 全局 users 表确保 test-seed@local 管理员，密码取 AUTH_TOKEN（与登录口径一致）；
    - 切到该租户调用 ensure_default_settings，补齐审批/知识库/设置等接口依赖的默认值。
    只补缺失行，不覆盖已存在的配置；测试间隔离由函数级差集清理负责。
    """

    from app.config import get_settings
    from app.db import bypass_tenant_filter, create_db_engine
    from app.models.tenant import Tenant
    from app.models.user import User
    from app.request_context import set_tenant_id, tenant_id_var
    from app.services.platform.app_settings_service import ensure_default_settings
    from app.services.platform.auth_service import hash_password

    engine = create_db_engine(get_settings().database_url)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sm() as db:
            with bypass_tenant_filter():
                if await db.scalar(select(Tenant).where(Tenant.id == TEST_TENANT_ID)) is None:
                    db.add(
                        Tenant(
                            id=TEST_TENANT_ID,
                            name="测试租户",
                            slug="test-seed",
                            status="active",
                        )
                    )
                if await db.scalar(select(User).where(User.email == TEST_ADMIN_EMAIL)) is None:
                    db.add(
                        User(
                            email=TEST_ADMIN_EMAIL,
                            display_name="Test Admin",
                            password_hash=hash_password(get_settings().auth_token),
                            role="admin",
                            status="active",
                            tenant_id=TEST_TENANT_ID,
                            is_platform_admin=False,
                        )
                    )
            await db.commit()

        token = set_tenant_id(TEST_TENANT_ID)
        try:
            async with sm() as db:
                await ensure_default_settings(db)
        finally:
            tenant_id_var.reset(token)
        yield
    finally:
        await engine.dispose()


async def with_isolated_tenant(fn):
    """在固定测试租户里跑测试体，与真实业务租户隔离。

    会话级 seed fixture 保证租户与管理员已存在；这里只切上下文。
    返回测试体的结果。
    """

    from app.config import get_settings
    from app.db import create_db_engine
    from app.request_context import set_tenant_id, tenant_id_var

    engine = create_db_engine(get_settings().database_url)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    try:
        token = set_tenant_id(TEST_TENANT_ID)
        try:
            async with sm() as db:
                return await fn(db)
        finally:
            tenant_id_var.reset(token)
    finally:
        await engine.dispose()


async def default_llm() -> tuple[str, str]:
    """返回系统当前默认 (provider, model)，真调 LLM 的测试用它，禁止写死模型。

    与新建会话/列表页的默认选择同源（get_default_selection），默认变更时测试自动跟随。
    """

    from app.db import SessionLocal
    from app.services.platform.llm_config import get_default_selection

    async with SessionLocal() as db:
        return await get_default_selection(db)


async def collect_turn_events(
    client: httpx.AsyncClient,
    session_id: str,
    body: dict,
    headers: dict | None = None,
) -> list[tuple[str, dict]]:
    """发起流式回合并收集全部帧，返回 [(event, data), ...]。

    POST /messages/stream 现在只登记回合、立即返回 turn_id，帧不随该响应返回；
    所有订阅者统一走 GET /events?turn_id= 读 Redis 帧流（支持补发+续推）。
    本 helper 按新契约两段式消费，等 done 帧再返回，避免读消息历史时撞落库竞态。
    """

    resp = await client.post(
        f"/api/v1/chat/sessions/{session_id}/messages/stream",
        json=body,
        headers=headers,
    )
    resp.raise_for_status()
    turn_id = resp.json()["turn_id"]

    frames: list[tuple[str, dict]] = []
    async with client.stream(
        "GET",
        f"/api/v1/chat/sessions/{session_id}/events",
        params={"turn_id": turn_id},
        headers=headers,
    ) as events:
        events.raise_for_status()
        event_name = ""
        async for line in events.aiter_lines():
            if line.startswith("event:"):
                event_name = line[6:].strip()
                continue
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if raw == "":
                continue
            data = json.loads(raw)
            frames.append((event_name, data))
            if event_name == "done":
                break
    return frames


@pytest.fixture(autouse=True)
def _test_tenant_context() -> Generator[None, None, None]:
    """直连 DB 的测试统一在固定测试租户下跑，与真实租户隔离。

    与 require_auth 中间件对每个请求做的事一致；测试需要写 TenantScopedMixin 表，
    tenant_id 列默认值 require_tenant_id() 在无上下文时会显式失败。
    测试租户与管理员由会话级 seed fixture 保证存在。
    """

    from app.request_context import set_tenant_id, tenant_id_var

    token = set_tenant_id(TEST_TENANT_ID)
    try:
        yield
    finally:
        tenant_id_var.reset(token)


@pytest.fixture(autouse=True)
async def _cleanup_test_data() -> AsyncGenerator[None, None]:
    """每个测试结束后删除它新增、且归属测试租户的数据库行。

    差集语义：测试前快照各表主键，测试后按差集删除新增行；再按 tenant_id 白名单
    （固定测试租户 + 本次测试自建租户）过滤，真实租户数据一律不动。删除按外键
    依赖逆序，在同一事务内完成。清理失败只记日志，不掩盖测试本身的失败。
    """

    from app.db import SessionLocal

    before: dict[str, set[str]] | None = None
    async with SessionLocal() as db:
        try:
            before = await _snapshot(db)
        except Exception:  # noqa: BLE001 - 快照失败不能阻断测试
            pass
    try:
        yield
    finally:
        if before is not None:
            async with SessionLocal() as db:
                try:
                    deleted = await _cleanup_new_rows(db, before)
                    if deleted:
                        logger.info(
                            "测试数据清理完成 deleted=%s allowed_tenants=%s",
                            deleted,
                            TEST_TENANT_ID,
                        )
                except Exception as exc:  # noqa: BLE001 - 清理失败不能掩盖测试失败
                    logger.warning("测试数据清理失败 err=%s", exc)


@pytest.fixture(autouse=True)
async def _redis_connection() -> AsyncGenerator[None, None]:
    """直连服务的测试不经过 lifespan：这里显式连接真 Redis，结束关闭。

    强依赖约束不变——业务代码仍要求先 connect 才能 get_redis；只是测试夹具
    代替 lifespan 完成初始化。用的是真 Redis（禁 mock）。
    """

    from app.redis import close, connect

    await connect()
    try:
        yield
    finally:
        await close()


def load_env() -> dict[str, str]:
    path = ROOT / ".env"
    if not path.is_file():
        return {}
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line == "" or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


@pytest.fixture
def env() -> dict[str, str]:
    return load_env()


@pytest.fixture
def api_base(env: dict[str, str]) -> str:
    host = env.get("HOST", "127.0.0.1")
    port = env.get("PORT", "18080")
    return f"http://{host}:{port}"


async def login_access_token(client: httpx.AsyncClient, env: dict[str, str]) -> str:
    """用固定测试账号登录：HTTP 测试的数据落在测试租户，不碰真实管理员数据。"""
    email = TEST_ADMIN_EMAIL
    password = env.get("AUTH_TOKEN")
    if not password:
        pytest.skip("缺少 AUTH_TOKEN")
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    if resp.status_code != 200:
        pytest.skip(f"登录失败 status={resp.status_code} body={resp.text}")
    token = resp.json().get("access_token")
    if not isinstance(token, str) or token == "":
        pytest.skip("登录响应缺少 access_token")
    return token
