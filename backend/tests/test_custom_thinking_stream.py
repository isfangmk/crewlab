
"""真实 custom 模型：开/关思考时 SSE 与上游 thinking 字段是否对齐。"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.adk_runtime.agent_factory import apply_thinking_extra
from app.db import create_db_engine
from tests.conftest import collect_turn_events

ROOT = Path(__file__).resolve().parents[1]
PROMPT = (
    "逐步推理：水池 A 管 6 小时装满，B 管 8 小时装满，出水管 12 小时放空。"
    "三管同开多少小时装满？只给最终小时数。不要调用工具。"
)


def _load_env() -> dict[str, str]:
    path = ROOT / ".env"
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line == "" or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


async def _custom_model() -> str:
    """从真实配置读 custom 默认模型，不写死（白名单变更时测试自动跟随）。"""

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.config import get_settings
    from app.models.llm import LlmProvider

    engine = create_db_engine(get_settings().database_url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            provider = await db.scalar(
                select(LlmProvider).where(LlmProvider.provider_id == "custom")
            )
            if provider is None:
                pytest.skip("custom provider 未配置，跳过 thinking 校验")
            return provider.default_model
    finally:
        await engine.dispose()


async def _one_turn(
    client: httpx.AsyncClient, *, thinking_enabled: bool, model: str
) -> dict[str, object]:
    cr = await client.post(
        "/api/v1/chat/sessions",
        json={
            "title": f"thinking-test-{thinking_enabled}",
            "provider": "custom",
            # 须在 custom 配置的 models 白名单内（resolve_model 校验）
            "model": model,
            "agent_id": "default",
        },
    )
    cr.raise_for_status()
    session_id = cr.json()["id"]

    # POST 只返回 turn_id，帧走 GET /events（collect_turn_events 按新契约两段式消费）
    frames = await collect_turn_events(
        client,
        session_id,
        {
            "content": PROMPT,
            "thinking_enabled": thinking_enabled,
            "web_search_enabled": False,
            "mentions": [],
            "attachment_ids": [],
        },
    )
    thinking_n = sum(1 for event, _ in frames if event == "thinking_delta")
    assistant_n = sum(1 for event, _ in frames if event == "assistant_delta")
    for event, data in frames:
        if event == "error":
            raise RuntimeError(data)

    return {
        "session_id": session_id,
        "thinking_n": thinking_n,
        "assistant_n": assistant_n,
    }


async def _upstream_reasoning_chunks(*, thinking_type: str) -> int:
    """直连 custom 上游，确认 thinking 字段能逼出 reasoning_content。"""

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.config import get_settings
    from app.models.llm import LlmProvider

    # 不复用 app.db 的全局连接池：同进程里前面的测试可能已在别的 event loop
    # 上建过连接，复用会撞上 "Event loop is closed"。这里自建自弃。
    engine = create_db_engine(get_settings().database_url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            p = await db.scalar(
                select(LlmProvider).where(LlmProvider.provider_id == "custom")
            )
            if p is None:
                pytest.skip("custom provider 未配置，跳过上游 thinking 校验")
            base_url, api_key, model = p.base_url, p.api_key, p.default_model
    finally:
        await engine.dispose()

    body = {
        "model": model,
        "messages": [{"role": "user", "content": PROMPT}],
        "stream": True,
        "max_tokens": 1024,
        # 与产品注入同源：网关认哪种形态由 apply_thinking_extra 统一决定
        **apply_thinking_extra(
            {}, thinking_enabled=thinking_type == "enabled", provider_id="custom"
        ),
    }
    reason_n = 0
    async with httpx.AsyncClient(timeout=120.0) as client:
        async with client.stream(
            "POST",
            f"{base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json=body,
        ) as r:
            r.raise_for_status()
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                data = json.loads(payload)
                delta = ((data.get("choices") or [{}])[0].get("delta")) or {}
                rc = delta.get("reasoning_content")
                if isinstance(rc, str) and rc != "":
                    reason_n += 1
    return reason_n


@pytest.mark.asyncio
async def test_custom_thinking_toggle_controls_thinking_delta() -> None:
    from tests.conftest import load_env, login_access_token

    env = load_env()
    host = env.get("HOST", "127.0.0.1")
    port = env.get("PORT", "18080")
    base = f"http://{host}:{port}"

    # 按产品注入形态开思考，上游应能吐 reasoning（证明形态有效）；disabled 偶发仍吐，
    # 因此关思考的硬保证落在工作台 SSE 过滤，而不是上游自律。
    on_up = 0
    for _ in range(3):
        on_up = await _upstream_reasoning_chunks(thinking_type="enabled")
        if on_up >= 1:
            break
    if on_up == 0:
        # 网关不按产品注入形态吐 reasoning_content（上游实现变了）时，
        # 下面的「关思考过滤」失去对照组，跳过不假装通过
        pytest.skip("上游未按产品注入形态吐 reasoning_content（网关实现可能已变）")

    model = await _custom_model()

    try:
        async with httpx.AsyncClient(base_url=base, timeout=120.0) as client:
            health = await client.get("/healthz")
            if health.status_code != 200:
                pytest.skip(f"后端未就绪 status={health.status_code}")
            token = await login_access_token(client, env)
            client.headers["Authorization"] = f"Bearer {token}"

            # 关思考：即便上游仍吐 reasoning_content，工作台也不得出 thinking_delta
            for _ in range(2):
                off = await _one_turn(client, thinking_enabled=False, model=model)
                assert off["thinking_n"] == 0, off
                assert off["assistant_n"] >= 1, off

            # 开思考：上游偶发不吐 reasoning，最多重试 3 次
            on = None
            for _ in range(3):
                candidate = await _one_turn(client, thinking_enabled=True, model=model)
                on = candidate
                if int(candidate["thinking_n"]) >= 1:
                    break
            assert on is not None
            assert int(on["thinking_n"]) >= 1, on
            assert int(on["assistant_n"]) >= 1, on
    except httpx.ConnectError as exc:
        pytest.skip(f"无法连接后端 {base}: {exc}")
