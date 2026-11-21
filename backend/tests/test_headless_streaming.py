"""headless SSE 流式：真实 LLM 验证逐字增量与终包去重。

流式汇总要逐字推正文，必须验证两件事：真能拿到多个 partial 增量，
且 ADK 终包对整段的回放被跳过（否则正文翻倍）。用系统默认 LLM 跑一个
最小回合，不写库、不 mock；断言 delta 拼接与最终结论一致。
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.adk_runtime.agent_factory import build_chat_agent
from app.adk_runtime.headless import WorkerBudget, run_headless_turn
from app.db import SessionLocal
from app.models.llm import LlmProvider
from tests.conftest import default_llm


@pytest.mark.asyncio
async def test_headless_streaming_deltas_match_conclusion() -> None:
    # 用系统默认 provider/model，不写死（默认变更时测试自动跟随）
    provider, model = await default_llm()
    # 从真实业务库读 provider 配置，不硬编码 SQLite 路径（业务库已切 PostgreSQL）。
    async with SessionLocal() as db:
        row = (
            await db.execute(
                select(LlmProvider).where(
                    LlmProvider.provider_id == provider, LlmProvider.enabled.is_(True)
                )
            )
        ).scalar_one_or_none()
    if row is None:
        pytest.skip(f"无可用的默认 provider: {provider}")
    api_key, base_url, model_prefix = row.api_key, row.base_url, row.model_prefix

    agent = build_chat_agent(
        provider_id=provider,
        model=model,
        base_url=base_url,
        api_key=api_key,
        agent_name="verify-stream",
        agent_description="流式验证",
        persona_instruction="直接输出正文，不要工具、不要 JSON、不要输出思考过程。",
        thinking_enabled=False,
        model_prefix=model_prefix,
        include_builtin_tools=False,
        include_ask_user=False,
        include_followups=False,
        skills=[],
        knowledge_scope=None,
    )

    deltas: list[str] = []

    async def on_delta(delta: str, partial: bool) -> None:
        deltas.append(delta)

    async def log(line: str, tool: str = "") -> None:
        pass

    result = await run_headless_turn(
        agent=agent,
        app_name="verify_stream",
        prompt="用三句话介绍北京的秋天，每句独立一行。",
        budget=WorkerBudget(max_steps=2, timeout_seconds=60, token_budget=20000),
        log=log,
        stop_check=lambda: False,
        opening="验证开始",
        closing="验证结束",
        on_text_delta=on_delta,
    )

    assert result.status == "succeeded", result.error
    # 真流式：拿到多个增量，而不是一次性整段
    assert len(deltas) > 1, "SSE 模式未产生逐字增量"
    # 终包去重后：增量拼接 == 最终落库正文（不多不少，正文不翻倍）
    assert "".join(deltas) == result.conclusion
