"""插话中断：ADK 的 INVOCATION_ABORTED 不应被当成回合失败。

用 Event 对象 + 最小 runner（只提供 run_async 异步生成器）驱动
_iter_runner_events，验证中断置位时不发 error 帧、以 done 收尾；未中断时
仍发 error 帧，且错误帧后不再补 done。
"""
from __future__ import annotations

import asyncio
from typing import Any

import pytest
from google.adk.events import Event
from google.genai import types

from app.adk_runtime.run_plugins import RunMetrics
from app.adk_runtime.stream_bridge import SseFrame, _iter_runner_events


class _StubRunner:
    def __init__(self, events: list[Event]) -> None:
        self._events = events

    async def run_async(self, **_: Any):
        for event in self._events:
            yield event


async def _collect(
    events: list[Event],
    abort_set: bool,
    metrics: RunMetrics | None = None,
) -> list[SseFrame]:
    signal = asyncio.Event()
    if abort_set:
        signal.set()
    runner = _StubRunner(events)
    return [
        frame
        async for frame in _iter_runner_events(
            runner=runner,  # type: ignore[arg-type]
            user_id="user-1",
            session_id="s-interrupt-1",
            new_message=types.Content(role="user", parts=[types.Part(text="你好")]),
            model="test-model",
            thinking_enabled=False,
            metrics=metrics or RunMetrics(),
            abort_signal=signal,
        )
    ]


@pytest.mark.asyncio
async def test_interrupted_abort_yields_done_not_error() -> None:
    frames = await _collect(
        [Event(errorCode="INVOCATION_ABORTED", errorMessage="aborted by client")],
        abort_set=True,
    )
    assert frames, "中断回合也必须给出终态帧"
    assert all(f.event != "error" for f in frames), "插话中断不应产生 error 帧"
    assert frames[-1].event == "done", "中断应以 done 收尾"


@pytest.mark.asyncio
async def test_real_error_still_yields_error_and_no_done() -> None:
    frames = await _collect(
        [Event(errorCode="INTERNAL_ERROR", errorMessage="执行失败")],
        abort_set=False,
    )
    assert frames
    assert frames[-1].event == "error", "非中断的真实错误必须发 error 终态帧"
    assert "执行失败" in frames[-1].data["error"]
    assert all(f.event != "done" for f in frames), "错误帧后不能补 done，否则前端误判成功"


@pytest.mark.asyncio
async def test_done_frame_carries_metrics_and_text_flag() -> None:
    """正常收尾的 done 帧带齐插件口径的用量/耗时与正文标记。"""
    metrics = RunMetrics(
        prompt_tokens=3,
        completion_tokens=2,
        total_tokens=5,
        first_token_ms=7,
        duration_ms=42,
    )
    frames = await _collect(
        [
            Event(
                content=types.Content(role="model", parts=[types.Part(text="你好")]),
                partial=True,
            )
        ],
        abort_set=False,
        metrics=metrics,
    )
    done = frames[-1]
    assert done.event == "done"
    assert done.data["usage"]["total_tokens"] == 5
    assert done.data["duration_ms"] == 42
    assert done.data["first_token_ms"] == 7
    assert done.data["had_final_text"] is True
