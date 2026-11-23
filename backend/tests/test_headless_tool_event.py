"""headless 结构化工具过程事件：真实 LLM 调用真实 FunctionTool 验证参数/意图/返回。

node_log 只有文本行，没法展示参数与调用原因；新增的 on_tool_event 在
function_call/function_response 处推结构化数据。这里用系统默认 LLM + 一个
确定性只读测试工具跑一个最小回合，验证事件确实带齐参数、意图与返回，
不 mock 模型、不 mock 执行缝。
"""

from __future__ import annotations

import pytest

from google.adk.agents import LlmAgent
from google.adk.models.lite_llm import LiteLlm
from google.adk.tools import FunctionTool

from app.adk_runtime.headless import WorkerBudget, run_headless_turn
from app.services.platform.llm_config import compose_litellm_model
from tests.conftest import default_llm


async def lookup_city_code(city: str) -> dict:
    """查询城市的三字代码，输入城市中文名，返回代码。"""
    return {"city": city, "code": {"北京": "BJS", "上海": "SHA"}.get(city, "UNK")}


@pytest.mark.asyncio
async def test_headless_tool_event_carries_args_intent_response() -> None:
    provider, model = await default_llm()
    from app.db import SessionLocal
    from app.models.llm import LlmProvider
    from sqlalchemy import select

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

    agent = LlmAgent(
        name="verify_tool_event",
        model=LiteLlm(
            model=compose_litellm_model(
                provider_id=provider, model_prefix=row.model_prefix, model=model
            ),
            api_base=row.base_url,
            api_key=row.api_key,
        ),
        description="工具事件验证",
        instruction=(
            "你是验证助手。调用 lookup_city_code 前先用一句话说明为什么要查，"
            "然后调用它查北京，最后用一句话回答代码。"
        ),
        tools=[FunctionTool(lookup_city_code)],
    )

    events: list[dict] = []

    async def on_event(payload: dict) -> None:
        events.append(payload)

    async def log(line: str, tool: str = "") -> None:
        pass

    result = await run_headless_turn(
        agent=agent,
        app_name="verify_tool_event",
        prompt="查一下北京的代码。",
        budget=WorkerBudget(max_steps=4, timeout_seconds=90, token_budget=20000),
        log=log,
        stop_check=lambda: False,
        opening="验证开始",
        closing="验证结束",
        on_tool_event=on_event,
    )

    assert result.status == "succeeded", result.error
    calls = [e for e in events if e["phase"] == "tool_call"]
    results = [e for e in events if e["phase"] == "tool_result"]
    assert len(calls) >= 1 and len(results) >= 1
    call = calls[0]
    assert call["tool"] == "lookup_city_code"
    assert call["args"] and call["args"].get("city") == "北京"
    assert call["intent"].strip(), "调用前说明未作为意图捕获"
    assert results[0]["response"] and results[0]["call_id"] == call["call_id"]
