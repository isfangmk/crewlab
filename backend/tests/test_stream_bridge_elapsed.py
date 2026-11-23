"""SSE 文本帧 elapsed_ms 测试：验证首帧归零、后续帧按流入时间递增。

纯函数调用真实 _answer_delta_frame / _thought_delta_frame，不 mock、不打桩执行缝。
"""
from app.adk_runtime.stream_bridge import (
    _TurnBuffer,
    _answer_delta_frame,
    _thought_delta_frame,
)


def test_answer_delta_elapsed_ms_starts_at_zero_and_grows():
    buf = _TurnBuffer()
    first = _answer_delta_frame(buf, "你", is_partial=True)
    second = _answer_delta_frame(buf, "好", is_partial=True)

    assert first is not None
    assert second is not None
    assert first.data["elapsed_ms"] == 0
    # 后续帧 elapsed_ms 单调不减（同一气泡起点）
    assert second.data["elapsed_ms"] >= first.data["elapsed_ms"]
    assert first.data["message_id"] == second.data["message_id"]


def test_thought_delta_elapsed_ms_starts_at_zero_and_grows():
    buf = _TurnBuffer()
    first = _thought_delta_frame(buf, "让", is_partial=True, thinking_enabled=True)
    second = _thought_delta_frame(buf, "我", is_partial=True, thinking_enabled=True)

    assert first is not None
    assert second is not None
    assert first.data["elapsed_ms"] == 0
    assert second.data["elapsed_ms"] >= first.data["elapsed_ms"]
    assert first.data["message_id"] == second.data["message_id"]


def test_answer_terminal_replay_emits_empty_final_frame():
    """ADK 终包回放已推 partial 的整段时，文本不重复下发，但发空终帧通知段结束。"""
    buf = _TurnBuffer()
    first = _answer_delta_frame(buf, "你", is_partial=True)
    assert first is not None

    # 终包把整段文本再推一次（is_partial=False），应被去重为空终帧
    terminal = _answer_delta_frame(buf, "你好", is_partial=False)
    assert terminal is not None
    assert terminal.event == "assistant_delta"
    assert terminal.data["delta"] == ""
    assert terminal.data["partial"] is False
    assert terminal.data["final"] is True
    assert terminal.data["message_id"] == first.data["message_id"]
    assert terminal.data["elapsed_ms"] >= 0


def test_thought_terminal_replay_emits_empty_final_frame():
    buf = _TurnBuffer()
    first = _thought_delta_frame(buf, "让", is_partial=True, thinking_enabled=True)
    assert first is not None

    terminal = _thought_delta_frame(buf, "让我", is_partial=False, thinking_enabled=True)
    assert terminal is not None
    assert terminal.event == "thinking_delta"
    assert terminal.data["delta"] == ""
    assert terminal.data["partial"] is False
    assert terminal.data["final"] is True
    assert terminal.data["message_id"] == first.data["message_id"]
    assert terminal.data["elapsed_ms"] >= 0


def test_answer_terminal_without_partial_still_streams_normally():
    """没有先推过 partial 的终包按正文正常下发，不误标 final。"""
    buf = _TurnBuffer()
    only = _answer_delta_frame(buf, "整段", is_partial=False)
    assert only is not None
    assert only.data["delta"] == "整段"
    assert only.data.get("final") is not True


def test_answer_and_thought_have_independent_clocks():
    buf = _TurnBuffer()
    answer = _answer_delta_frame(buf, "正文", is_partial=True)
    thought = _thought_delta_frame(buf, "思考", is_partial=True, thinking_enabled=True)
    assert answer is not None and thought is not None
    # 两条流各自首帧都从 0 起，互不干扰
    assert answer.data["elapsed_ms"] == 0
    assert thought.data["elapsed_ms"] == 0
