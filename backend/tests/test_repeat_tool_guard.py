"""重复工具调用熔断：前 threshold 次放行，第 threshold+1 次短路返回提示。

按 (invocation_id, 工具名+参数) 计数；参数不同或不同 invocation 互不干扰。
计数在 before 阶段累加（ADK 的 plugin after 回调会被前一个 plugin 的返回值短路）。
用真实 plugin 回调驱动，不 mock 计数逻辑。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.adk_runtime.repeat_tool_guard import RepeatToolGuardPlugin, _signature


def _ctx(invocation_id: str) -> SimpleNamespace:
    return SimpleNamespace(invocation_id=invocation_id)


@pytest.mark.asyncio
async def test_repeat_guard_blocks_same_call_after_threshold() -> None:
    plugin = RepeatToolGuardPlugin(threshold=3)
    tool = SimpleNamespace(name="query_metric")
    args = {"metric": "response_time", "window": "19:30~20:00"}
    ctx = _ctx("inv-1")

    # 前 3 次放行
    for _ in range(3):
        assert await plugin.before_tool_callback(tool=tool, tool_args=args, tool_context=ctx) is None

    # 第 4 次：短路
    blocked = await plugin.before_tool_callback(tool=tool, tool_args=args, tool_context=ctx)
    assert blocked is not None and "query_metric" in blocked["error"]
    assert "相同参数" in blocked["error"]


@pytest.mark.asyncio
async def test_repeat_guard_isolated_by_args_and_invocation() -> None:
    plugin = RepeatToolGuardPlugin(threshold=2)
    tool = SimpleNamespace(name="query_metric")
    a = {"window": "A"}
    b = {"window": "B"}

    async def _three(inv: str, args: dict) -> int:
        blocked = 0
        for _ in range(3):
            if await plugin.before_tool_callback(tool=tool, tool_args=args, tool_context=_ctx(inv)):
                blocked += 1
        return blocked

    # 同 invocation、每组参数各自计数；参数 A 连调 3 次 → 拦 1 次
    assert await _three("inv-1", a) == 1
    assert await _three("inv-1", b) == 1
    # 新 invocation 计数独立 → 参数 A 重新放行
    assert await _three("inv-2", a) == 1


def test_signature_is_stable_regardless_of_arg_order() -> None:
    assert _signature("t", {"a": 1, "b": 2}) == _signature("t", {"b": 2, "a": 1})
    assert _signature("t", {"a": 1}) != _signature("t", {"a": 2})
