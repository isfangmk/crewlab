"""插话中断：ADK 的 INVOCATION_ABORTED 不应被当成回合失败。

用真实 Event 对象 + 最小 runner（只提供 run_async 异步生成器）驱动真实
_iter_runner_events，验证中断置位时不发 error 帧、以 done 收尾；未中断时
仍发 error 帧。
"""
from __future__ import annotations

import asyncio
from typing import Any

import pytest
from google.adk.events import Event
from google.genai import types

from app.adk_runtime.stream_bridge import SseFrame, _iter_runner_events


class _StubRunner:
    def __init__(self, events: list[Event]) -> None:
        self._events = events

    async def run_async(self, **_: Any):
        for event in self._events:
            yield event


async def _collect(events: list[Event], abort_set: bool) -> list[SseFrame]:
    signal = asyncio.Event()
    if abort_set:
        signal.set()
    return [
        frame
        async for frame in _iter_runner_events(
            runner=_StubRunner(events),  # type: ignore[arg-type]
            user_id="user-1",
            session_id="s-interrupt-1",
            new_message=types.Content(role="user", parts=[types.Part(text="你好")]),
            model="test-model",
            thinking_enabled=False,
            abort_signal=signal,
        )
    ]


@pytest.mark.asyncio
async def test_interrupted_abort_yields_done_not_error() -> None:
    frames = await _collect(
        [Event(error_code="INVOCATION_ABORTED", error_message="aborted by client")],
        abort_set=True,
    )
    assert frames, "中断回合也必须给出终态帧"
    assert all(f.event != "error" for f in frames), "插话中断不应产生 error 帧"
    assert frames[-1].event == "done", "中断应以 done 收尾"


@pytest.mark.asyncio
async def test_real_error_still_yields_error() -> None:
    frames = await _collect(
        [Event(error_code="INTERNAL_ERROR", error_message="执行失败")],
        abort_set=False,
    )
    assert frames
    assert frames[-1].event == "error", "非中断的真实错误必须发 error 终态帧"
    assert "执行失败" in frames[-1].data["error"]
