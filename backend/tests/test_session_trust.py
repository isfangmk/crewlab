"""会话级免审：批准时选免审范围后，名单内工具放行；澄清提问不受影响。"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from google.adk.tools.tool_confirmation import ToolConfirmation

from app.adk_runtime.tool_approval import (
    _PENDING_CONFIRMATION_ERROR,
    _RULE_BLOCKED_ERROR,
    SESSION_TRUST_KEY,
    build_before_tool_callback,
)


def _fake_tool_context(confirmation: ToolConfirmation | None, state: dict | None = None):
    """手写 tool_context 双替身（同 test_ask_user 的 SimpleNamespace 风格）。"""

    requested: list[str] = []

    def request_confirmation(hint: str = "") -> None:
        requested.append(hint)

    ctx = SimpleNamespace(
        tool_confirmation=confirmation,
        actions=SimpleNamespace(skip_summarization=False),
        function_call_id=f"call_{uuid.uuid4().hex[:8]}",
        request_confirmation=request_confirmation,
        state={} if state is None else state,
        session=SimpleNamespace(id="session-1"),
    )
    return ctx, requested


class _FakeTool:
    name = "mcp__add-work__whoami"


@pytest.mark.asyncio
async def test_trust_all_payload_opens_trust_for_all_tools() -> None:
    """确认帧带 trust_session="all" 时置全量免审并放行本次调用。"""

    callback = build_before_tool_callback({"mcp__add-work__whoami"})
    ctx, requested = _fake_tool_context(
        ToolConfirmation(confirmed=True, payload={"trust_session": "all"})
    )
    result = await callback(_FakeTool(), {"real_name": "测试"}, ctx)
    assert result is None
    assert requested == []
    assert ctx.state[SESSION_TRUST_KEY] == "all"


@pytest.mark.asyncio
async def test_trust_tool_payload_opens_trust_for_single_tool() -> None:
    """确认帧带 trust_session="tool" 时把该工具加进免审名单。"""

    callback = build_before_tool_callback({"mcp__add-work__whoami"})
    ctx, requested = _fake_tool_context(
        ToolConfirmation(confirmed=True, payload={"trust_session": "tool"})
    )
    result = await callback(_FakeTool(), {}, ctx)
    assert result is None
    assert requested == []
    assert ctx.state[SESSION_TRUST_KEY] == ["mcp__add-work__whoami"]


@pytest.mark.asyncio
async def test_session_trust_skips_confirmation() -> None:
    """已置免审的会话，名单内工具直接放行，不再弹审批。"""

    callback = build_before_tool_callback({"mcp__add-work__whoami"})

    ctx_all, requested_all = _fake_tool_context(None, state={SESSION_TRUST_KEY: "all"})
    assert await callback(_FakeTool(), {}, ctx_all) is None
    assert requested_all == []

    ctx_tool, requested_tool = _fake_tool_context(
        None, state={SESSION_TRUST_KEY: ["mcp__add-work__whoami"]}
    )
    assert await callback(_FakeTool(), {}, ctx_tool) is None
    assert requested_tool == []


@pytest.mark.asyncio
async def test_trust_single_tool_does_not_cover_other_tools() -> None:
    """单工具免审只覆盖名单内的工具；名单外的工具照常暂停等确认。"""

    callback = build_before_tool_callback({"mcp__add-work__whoami", "mcp__add-work__list_dir"})
    ctx, requested = _fake_tool_context(
        None, state={SESSION_TRUST_KEY: ["mcp__add-work__whoami"]}
    )
    result = await callback(SimpleNamespace(name="mcp__add-work__list_dir"), {}, ctx)
    assert result == {"error": _PENDING_CONFIRMATION_ERROR}
    assert len(requested) == 1


@pytest.mark.asyncio
async def test_without_trust_gate_still_pauses() -> None:
    """没有免审时闸门行为不变：暂停等确认。"""

    callback = build_before_tool_callback({"mcp__add-work__whoami"})
    ctx, requested = _fake_tool_context(None)
    result = await callback(_FakeTool(), {}, ctx)
    assert result == {"error": _PENDING_CONFIRMATION_ERROR}
    assert len(requested) == 1


@pytest.mark.asyncio
async def test_approval_rule_beats_session_trust() -> None:
    """审批规则优先于会话免审：require_approval/block 不被「不再询问」绕过。"""

    need = build_before_tool_callback(
        {"mcp__add-work__whoami"},
        rule_actions={"mcp__add-work__whoami": "require_approval"},
    )
    ctx, requested = _fake_tool_context(None, state={SESSION_TRUST_KEY: "all"})
    assert await need(_FakeTool(), {}, ctx) == {"error": _PENDING_CONFIRMATION_ERROR}
    assert len(requested) == 1

    blocked = build_before_tool_callback(
        {"mcp__add-work__whoami"},
        rule_actions={"mcp__add-work__whoami": "block"},
    )
    ctx2, requested2 = _fake_tool_context(None, state={SESSION_TRUST_KEY: "all"})
    assert await blocked(_FakeTool(), {}, ctx2) == {"error": _RULE_BLOCKED_ERROR}
    assert requested2 == []


@pytest.mark.asyncio
async def test_session_trust_does_not_skip_ask_user() -> None:
    """澄清提问不是审批：会话级免审不豁免 ask_user，照常暂停等作答。"""

    callback = build_before_tool_callback(set(), set())
    ctx, requested = _fake_tool_context(None, state={SESSION_TRUST_KEY: "all"})
    result = await callback(
        SimpleNamespace(name="ask_user"),
        {"question": "请补充中文姓名", "options": ["周一", "周三"], "fields": []},
        ctx,
    )
    assert result == {"error": _PENDING_CONFIRMATION_ERROR}
    assert len(requested) == 1
