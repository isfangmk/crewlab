"""四个横切插件的核心语义：用真实 Event 对象驱动插件回调，不 mock。

钉住：用量累加（禁止假 0）、首字时延、工具耗时、工具结果截断与错误兜底。
插件的 on_event_callback 必须返回 None——返回非 None 会短路后续插件与 agent 回调。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from google.adk.events import Event
from google.genai import types

from app.adk_runtime.run_plugins import (
    RunMetrics,
    ToolErrorPlugin,
    ToolResultBudgetPlugin,
    UsageTimingPlugin,
)


def _event_with(parts: list[types.Part], *, usage: tuple[int, int, int] | None = None) -> Event:
    event = Event(
        invocation_id="inv-1",
        author="model",
        content=types.Content(role="model", parts=parts),
    )
    if usage is not None:
        prompt, completion, total = usage
        event.usage_metadata = SimpleNamespace(
            prompt_token_count=prompt,
            candidates_token_count=completion,
            total_token_count=total,
        )
    return event


@pytest.mark.asyncio
async def test_usage_timing_accumulates_and_reports() -> None:
    metrics = RunMetrics()
    plugin = UsageTimingPlugin(metrics)
    await plugin.before_run_callback(invocation_context=None)

    # 首个 assistant 文本 → 首字时延
    first = await plugin.on_event_callback(
        invocation_context=None,
        event=_event_with(
            [types.Part(text="你")],
            usage=(10, 3, 13),
        ),
    )
    assert first is None  # 只观察，不短路
    assert metrics.prompt_tokens == 10
    assert metrics.completion_tokens == 3
    assert metrics.total_tokens == 13
    assert metrics.first_token_ms is not None

    # 第二次 usage 累加；thought 不触发首字时延
    await plugin.on_event_callback(
        invocation_context=None,
        event=_event_with(
            [types.Part(text="推理", thought=True)],
            usage=(5, 2, 7),
        ),
    )
    assert metrics.total_tokens == 20

    # 工具调用 → 返回：记工具耗时
    call = types.Part(function_call=types.FunctionCall(id="c1", name="t", args={}))
    response = types.Part(function_response=types.FunctionResponse(id="c1", name="t", response={}))
    await plugin.on_event_callback(invocation_context=None, event=_event_with([call]))
    await plugin.on_event_callback(invocation_context=None, event=_event_with([response]))
    assert "c1" in metrics.tool_durations_ms
    assert metrics.tool_durations_ms["c1"] >= 0

    await plugin.after_run_callback(invocation_context=None)
    assert metrics.duration_ms is not None
    assert metrics.duration_ms >= 0


@pytest.mark.asyncio
async def test_tool_result_budget_truncates_and_error_fallback() -> None:
    budget = ToolResultBudgetPlugin(1000)
    huge = "y" * 5000
    capped = await budget.after_tool_callback(
        tool=SimpleNamespace(name="t"),
        tool_args={},
        tool_context=SimpleNamespace(session=SimpleNamespace(id="s")),
        result={"content": [{"text": huge}]},
    )
    assert capped["content"][0]["text"].endswith("...[truncated by tool result budget]")
    assert len(capped["content"][0]["text"]) <= 1000

    error = await ToolErrorPlugin().on_tool_error_callback(
        tool=SimpleNamespace(name="boom"),
        tool_args={},
        tool_context=None,
        error=ValueError("炸了"),
    )
    assert "boom" in error["error"] and "炸了" in error["error"]
