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


def test_answer_and_thought_have_independent_clocks():
    buf = _TurnBuffer()
    answer = _answer_delta_frame(buf, "正文", is_partial=True)
    thought = _thought_delta_frame(buf, "思考", is_partial=True, thinking_enabled=True)
    assert answer is not None and thought is not None
    # 两条流各自首帧都从 0 起，互不干扰
    assert answer.data["elapsed_ms"] == 0
    assert thought.data["elapsed_ms"] == 0
