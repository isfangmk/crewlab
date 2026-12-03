"""FastAPI 入口。"""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import select, text
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api import (
    agents,
    approval_rules,
    approvals,
    artifacts,
    audit,
    auth,
    chat,
    events,
    health,
    integrations_llm,
    knowledge,
    knowledge_sources,
    mcp,
    memory,
    mentions,
    models,
    observability,
    publish,
    runtime_coverage,
    sandbox,
    secrets,
    shares,
    skills,
    system_settings,
    tenants,
    tools,
    triggers,
    usage,
    version,
    workflows,
)
from app.config import get_settings
from app.db import SessionLocal, engine
from app.logging_setup import setup_logging
from app.middleware_request_id import RequestIdMiddleware
from app.services.platform.app_settings_service import ensure_default_settings
from app.services.platform.auth_service import ensure_bootstrap_admin
from app.services.platform.llm_config import ensure_seed_provider

logger = logging.getLogger(__name__)

# 启动迁移用的 advisory lock key：多 worker 同时启动时只有一个跑 upgrade，
# 其余等待其提交后再继续（alembic 版本表本身不保证并发 upgrade 安全）。
_MIGRATION_LOCK_KEY = 0x414C454D42494331  # "ALEMBIC1"


async def _run_migrations() -> None:
    """启动时把 ORM 表结构升级到 head；多 worker 用 advisory lock 串行化。"""
    import asyncio
    from pathlib import Path

    from alembic import command
    from alembic.config import Config

    ini_path = Path(__file__).resolve().parents[1] / "alembic.ini"

    def _upgrade() -> None:
        command.upgrade(Config(str(ini_path)), "head")

    # 同一连接持有 session 级 advisory lock：lock -> upgrade -> unlock，
    # 保证其它 worker 在锁释放前拿不到锁，且升级期间连接不被池回收。
    async with engine.connect() as conn:
        await conn.execute(text("SELECT pg_advisory_lock(:key)"), {"key": _MIGRATION_LOCK_KEY})
        try:
            await asyncio.to_thread(_upgrade)
            logger.info("数据库迁移完成 target=head")
        finally:
            await conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": _MIGRATION_LOCK_KEY})


def _openai_error_type(status_code: int) -> tuple[str, str | None]:
    """OpenAI 客户端的错误类型口径；站内接口不受影响。"""

    if status_code == 401:
        return "authentication_error", "invalid_api_key"
    if status_code == 404:
        return "invalid_request_error", "not_found"
    if status_code == 429:
        return "rate_limit_error", "rate_limit_exceeded"
    if status_code >= 500:
        return "server_error", None
    return "invalid_request_error", None


async def _openai_http_exception_handler(request, exc: Exception):
    """/v1/* 用 OpenAI 的 {"error": {...}} 结构，其余路由保持 FastAPI 默认。"""

    if not isinstance(exc, StarletteHTTPException):
        raise exc
    if not request.url.path.startswith("/v1/"):
        return await http_exception_handler(request, exc)
    detail = exc.detail
    message = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)
    error_type, code = _openai_error_type(exc.status_code)
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {
                "message": message,
                "type": error_type,
                "param": None,
                "code": code,
            }
        },
        headers=exc.headers,
    )


async def _openai_validation_exception_handler(request, exc: Exception):
    """/v1/* 的参数校验失败按 OpenAI 口径返回 400，而不是 FastAPI 的 422。"""

    if not isinstance(exc, RequestValidationError):
        raise exc
    if not request.url.path.startswith("/v1/"):
        return await request_validation_exception_handler(request, exc)
    errors = exc.errors()
    first = errors[0] if errors else {}
    location = ".".join(
        str(part) for part in first.get("loc", ()) if part != "body"
    )
    message = str(first.get("msg", "请求参数无效"))
    if location != "":
        message = f"{location}: {message}"
    return JSONResponse(
        status_code=400,
        content={
            "error": {
                "message": message,
                "type": "invalid_request_error",
                "param": location or None,
                "code": "invalid_request",
            }
        },
    )


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    # 每次进程启动覆盖写入 logs/backend.log
    setup_logging(settings.log_level)
    logger.info("启动 AI 工作台后端 app=%s log_file=logs/backend.log", settings.app_name)

    # Redis 强依赖：先连并探活，连不上直接启动失败（不进 yield，服务不可用）
    from app.redis import close as close_redis
    from app.redis import connect as connect_redis

    await connect_redis()

    # 跨 worker 停止/共享标志广播：订阅后各 worker 才能收到其他 worker 的停止请求
    from app.services.platform.redis_distributed import start_stop_listener, stop_stop_listener

    await start_stop_listener()

    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    await _run_migrations()

    # 多租户：全空库时建 id=1 默认租户，供启动期 seed 与请求上下文使用。
    # 固定测试租户：测试统一在它下面造数据，与真实租户隔离（不靠测试各自随机建租户）。
    from app.request_context import set_tenant_id
    from app.db import bypass_tenant_filter
    from app.models.tenant import Tenant
    from app.models.user import User
    from app.services.platform.auth_service import hash_password
    from app.services.platform.app_settings_service import ensure_default_settings

    TEST_TENANT_ID = 90000001
    TEST_ADMIN_EMAIL = "test-seed@local"
    async with SessionLocal() as db:
        with bypass_tenant_filter():
            if await db.scalar(select(Tenant).where(Tenant.id == 1)) is None:
                db.add(Tenant(id=1, name="默认租户", slug="default", status="active"))
            if await db.scalar(select(Tenant).where(Tenant.id == TEST_TENANT_ID)) is None:
                db.add(Tenant(id=TEST_TENANT_ID, name="测试租户", slug="test-seed", status="active"))
            if await db.scalar(select(User).where(User.email == TEST_ADMIN_EMAIL)) is None:
                db.add(User(
                    email=TEST_ADMIN_EMAIL,
                    display_name="Test Admin",
                    password_hash=hash_password(settings.auth_token),
                    role="admin",
                    status="active",
                    tenant_id=TEST_TENANT_ID,
                    is_platform_admin=False,
                ))
        await db.commit()

    # 测试租户也要有默认配置：ensure_default_settings 按当前租户 ContextVar 写，
    # 启动期上面的 seed 只覆盖 id=1，测试租户此前从未 seed，导致审批/知识库/设置
    # 等接口因缺 key 返回 400。这里切到测试租户补一次，幂等。
    test_token = set_tenant_id(TEST_TENANT_ID)
    try:
        async with SessionLocal() as db:
            await ensure_default_settings(db)
    finally:
        from app.request_context import tenant_id_var

        tenant_id_var.reset(test_token)

    set_tenant_id(1)

    # 上次进程退出时可能留下 syncing 状态；启动后统一标为可重试的失败
    from app.services.knowledge.knowledge_source_service import recover_interrupted_syncs

    async with SessionLocal() as db:
        await recover_interrupted_syncs(db)

    # 向量存储与业务库分离：未启用时显式记录，向量依赖操作在调用点显式失败
    from app.vector_store import get_vector_store

    vector_store = get_vector_store()
    if vector_store is None:
        logger.warning(
            "向量存储未启用 VECTOR_BACKEND=%s：知识库切块/语义检索与 MCP 工具语义索引不可用",
            settings.vector_backend,
        )
    else:
        await vector_store.ensure_ready(settings.embedding_dim)

    from app.adk_runtime.session_store import prepare_adk_session_tables

    await prepare_adk_session_tables()

    async with SessionLocal() as db:
        await ensure_bootstrap_admin(db)
        await ensure_seed_provider(db)
        await ensure_default_settings(db)
        # 向量表 tool_name 必须与 wire 规则一致，否则检索装配会查错名。
        from app.services.mcp.tool_search_index import assert_embedding_names_consistent

        await assert_embedding_names_consistent(db)

    # 触发器调度循环随应用启停
    from app.services.workflow.trigger_scheduler import start_scheduler, stop_scheduler

    await start_scheduler()

    # 内置知识库文件同步：启动即导入一轮，之后按间隔轮询语料目录
    from app.services.knowledge.knowledge_vault_sync import start_vault_sync, stop_vault_sync

    await start_vault_sync()

    # MCP Server 探活：周期性轻量健康检查，状态三字段实时维护
    from app.services.mcp.mcp_health import start_mcp_health, stop_mcp_health

    await start_mcp_health()

    # 预热 litellm：ADK 到首个回合才懒加载它，冷导入约 10 秒会让进程的第一个问题白等；
    # 放后台任务预热——应用立即就绪，用户发首条消息前通常已完成（价格表已由
    # LITELLM_LOCAL_MODEL_COST_MAP 强制本地，不拉 GitHub）
    import asyncio
    import importlib

    warm_started = asyncio.get_running_loop().time()

    async def _warm_litellm() -> None:
        await asyncio.to_thread(importlib.import_module, "litellm")
        logger.info("litellm 预热完成 %.1fs", asyncio.get_running_loop().time() - warm_started)

    warm_task = asyncio.create_task(_warm_litellm())

    # 平台接口语义索引预热：把 OpenAPI 目录批量嵌入内存，供平台助手检索。
    # 失败不阻断启动——检索工具会在调用点显式报「索引未就绪」。
    async def _warm_platform_api_index() -> None:
        try:
            from app.services.platform.platform_api_index import warm_platform_api_index

            await warm_platform_api_index()
        except Exception:  # noqa: BLE001 — 预热失败只记日志，不阻断启动
            logger.exception("平台接口语义索引预热失败（平台助手检索不可用）")

    platform_index_task = asyncio.create_task(_warm_platform_api_index())

    yield
    warm_task.cancel()
    platform_index_task.cancel()
    for task in (warm_task, platform_index_task):
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001 — 收尾异常不该阻止后续清理
            logger.exception("预热任务收尾异常")
    await stop_mcp_health()
    await stop_vault_sync()
    await stop_scheduler()
    await stop_stop_listener()
    await close_redis()
    await engine.dispose()
    logger.info("后端已关闭")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app_name, lifespan=lifespan)
    # OpenAI 兼容端点使用标准错误体；其他路由维持 FastAPI 默认格式
    app.add_exception_handler(StarletteHTTPException, _openai_http_exception_handler)
    app.add_exception_handler(
        RequestValidationError, _openai_validation_exception_handler
    )
    app.add_middleware(RequestIdMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        # Content-Disposition 带下载文件名：不暴露的话前端 fetch 读不到，
        # 下载落盘只能回退到 'download'
        expose_headers=["Content-Disposition"],
    )
    app.include_router(health.router)
    app.include_router(health.router, prefix="/api/v1")
    app.include_router(auth.router, prefix="/api/v1")
    app.include_router(tenants.router, prefix="/api/v1")
    app.include_router(version.router, prefix="/api/v1")
    app.include_router(artifacts.router, prefix="/api/v1")
    app.include_router(memory.router, prefix="/api/v1")
    app.include_router(models.router, prefix="/api/v1")
    app.include_router(chat.router, prefix="/api/v1")
    app.include_router(events.router, prefix="/api/v1")
    app.include_router(approvals.router, prefix="/api/v1")
    app.include_router(approval_rules.router, prefix="/api/v1")
    app.include_router(mcp.router, prefix="/api/v1")
    app.include_router(agents.router, prefix="/api/v1")
    app.include_router(tools.router, prefix="/api/v1")
    app.include_router(skills.router, prefix="/api/v1")
    app.include_router(knowledge.router, prefix="/api/v1")
    app.include_router(knowledge_sources.router, prefix="/api/v1")
    app.include_router(mentions.router, prefix="/api/v1")
    app.include_router(secrets.router, prefix="/api/v1")
    app.include_router(shares.router, prefix="/api/v1")
    app.include_router(system_settings.router, prefix="/api/v1")
    app.include_router(integrations_llm.router, prefix="/api/v1")
    app.include_router(observability.router, prefix="/api/v1")
    app.include_router(usage.router, prefix="/api/v1")
    app.include_router(sandbox.router, prefix="/api/v1")
    app.include_router(audit.router, prefix="/api/v1")
    app.include_router(workflows.router, prefix="/api/v1")
    app.include_router(triggers.router, prefix="/api/v1")
    app.include_router(publish.router, prefix="/api/v1")
    app.include_router(runtime_coverage.router, prefix="/api/v1")
    # OpenAI 兼容端点在根路径，便于外部 SDK 直接指向工作台
    app.include_router(publish.public_router)
    return app


app = create_app()
