"""插话中断：ADK 的 INVOCATION_ABORTED 不应被当成回合失败。

用真实 Event 对象 + 最小 runner（只提供 run_async 异步生成器）驱动真实
_iter_runner_events，验证中断置位时不发 error 帧、以 done 收尾；未中断时
仍发 error 帧。
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest
from google.adk.events import Event
from google.genai import types

from app.adk_runtime.run_plugins import RunMetrics
from app.adk_runtime.stream_bridge import SseFrame, _iter_runner_events


class _StubRunner:
    def __init__(self, events: list[Event], rewind_fail: bool = False) -> None:
        self._events = events
        self._rewind_fail = rewind_fail
        self.rewound: list[str] = []

    async def run_async(self, **_: Any):
        for event in self._events:
            yield event

    async def rewind_async(self, **kwargs: Any) -> None:
        self.rewound.append(kwargs["rewind_before_invocation_id"])
        if self._rewind_fail:
            raise RuntimeError("Invocation ID not found")


async def _collect(
    events: list[Event],
    abort_set: bool,
    rewind_fail: bool = False,
    should_rewind: Callable[[], bool] | None = None,
) -> tuple[list[SseFrame], _StubRunner]:
    signal = asyncio.Event()
    if abort_set:
        signal.set()
    runner = _StubRunner(events, rewind_fail=rewind_fail)
    frames = [
        frame
        async for frame in _iter_runner_events(
            runner=runner,  # type: ignore[arg-type]
            user_id="user-1",
            session_id="s-interrupt-1",
            new_message=types.Content(role="user", parts=[types.Part(text="你好")]),
            model="test-model",
            thinking_enabled=False,
            metrics=RunMetrics(),
            abort_signal=signal,
            should_rewind=should_rewind,
        )
    ]
    return frames, runner


@pytest.mark.asyncio
async def test_interrupted_abort_yields_done_not_error() -> None:
    frames, _ = await _collect(
        [Event(error_code="INVOCATION_ABORTED", error_message="aborted by client")],
        abort_set=True,
    )
    assert frames, "中断回合也必须给出终态帧"
    assert all(f.event != "error" for f in frames), "插话中断不应产生 error 帧"
    assert frames[-1].event == "done", "中断应以 done 收尾"


@pytest.mark.asyncio
async def test_interrupted_abort_rewinds_invocation() -> None:
    """中断时经 ADK 官方 rewind 撤销本轮，避免下一轮延续被中断的旧任务。"""
    frames, runner = await _collect(
        [
            Event(
                error_code="INVOCATION_ABORTED",
                error_message="aborted by client",
                invocation_id="inv-to-rewind",
            )
        ],
        abort_set=True,
    )
    assert frames[-1].event == "done"
    assert runner.rewound == ["inv-to-rewind"]


@pytest.mark.asyncio
async def test_stop_abort_does_not_rewind() -> None:
    """停止触发的 abort 不 rewind：保留 ADK 上下文供「重新生成」。"""
    frames, runner = await _collect(
        [
            Event(
                error_code="INVOCATION_ABORTED",
                error_message="aborted by client",
                invocation_id="inv-stop",
            )
        ],
        abort_set=True,
        should_rewind=lambda: False,
    )
    assert frames[-1].event == "done"
    assert runner.rewound == []


@pytest.mark.asyncio
async def test_rewind_failure_still_yields_done() -> None:
    """rewind 抛错（invocation 不在 session）不能冒泡成 error 帧，否则红框复发。"""
    frames, runner = await _collect(
        [
            Event(
                error_code="INVOCATION_ABORTED",
                error_message="aborted by client",
                invocation_id="inv-not-found",
            )
        ],
        abort_set=True,
        rewind_fail=True,
    )
    assert frames[-1].event == "done"
    assert all(f.event != "error" for f in frames)
    assert runner.rewound == ["inv-not-found"]


@pytest.mark.asyncio
async def test_real_error_still_yields_error() -> None:
    frames, runner = await _collect(
        [Event(error_code="INTERNAL_ERROR", error_message="执行失败")],
        abort_set=False,
    )
    assert frames
    assert frames[-1].event == "error", "非中断的真实错误必须发 error 终态帧"
    assert "执行失败" in frames[-1].data["error"]
    assert runner.rewound == [], "真实错误不应触发 rewind"
