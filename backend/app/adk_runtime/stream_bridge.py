"""把 ADK Runner 事件桥接为前端 SSE 帧。

按模型事件时间线原样推送：先到的文本/工具先出，不做展示重排。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any  # noqa: I001 — used by extra_tools
from uuid import uuid4

from google.adk.agents._streaming_mode import StreamingMode
from google.adk.agents.run_config import RunConfig
from google.adk.events import Event
from google.adk.runners import Runner
from google.adk.sessions import BaseSessionService
from google.adk.utils._function_call_names import REQUEST_CONFIRMATION_FUNCTION_CALL_NAME
from google.genai import types

from app.adk_runtime.agent_factory import build_chat_agent
from app.adk_runtime.run_plugins import RunMetrics, build_runner_with_plugins
from app.services.knowledge.knowledge_scope import KnowledgeScope
from app.tools.builtin_names import all_builtin_tool_names
from app.tools.user_input import ASK_USER_TOOL_NAME

logger = logging.getLogger(__name__)

APP_NAME = "ai_workbench"


@dataclass(frozen=True)
class SseFrame:
    """一条 SSE 事件。"""

    event: str
    data: dict[str, Any]


@dataclass
class _TurnBuffer:
    """单回合去重与气泡切分状态（不重排事件）。"""

    seen_tool_call_ids: set[str] = field(default_factory=set)
    seen_tool_response_ids: set[str] = field(default_factory=set)
    seen_confirmation_fc_ids: set[str] = field(default_factory=set)
    assistant_message_id: str = field(default_factory=lambda: str(uuid4()))
    thinking_message_id: str = field(default_factory=lambda: str(uuid4()))
    # 本段助理气泡是否已流出过正文；随后出现工具时换新气泡，避免后到的字写回工具上方
    answer_streamed_in_bubble: bool = False
    had_answer_text: bool = False
    # 本回合已流式下发的正文累积，仅供插话中断时补写回 ADK session（DB 侧由 persister 落库）
    answer_parts: list[str] = field(default_factory=list)
    # answer_parts 中已补写回 ADK session 的字符数：中断补写只处理未落库的尾部，
    # 防止同一段正文被重复 append（ADK 终态事件已落库时尤其重要）。
    answer_persisted_chars: int = 0
    final_partial_seen: bool = False
    # 与正文同理：跳过 ADK 终包对已推 partial 思考的整段回放
    final_thought_partial_seen: bool = False
    pending_tool_names: dict[str, str] = field(default_factory=dict)
    pending_tool_args: dict[str, dict[str, Any]] = field(default_factory=dict)
    # 正文/思考气泡的 monotonic 起点：首帧 delta 时置位，帧内带 elapsed_ms 供前端算流入耗时
    answer_started_at: float | None = None
    thinking_started_at: float | None = None


def _answer_text_from_content(content: types.Content | None) -> str:
    """正文：排除 thought=True（reasoning 不进 assistant_delta）。"""

    if content is None or content.parts is None:
        return ""
    chunks: list[str] = []
    for part in content.parts:
        if getattr(part, "thought", False) is True:
            continue
        text = getattr(part, "text", None)
        if isinstance(text, str) and text != "":
            chunks.append(text)
    return "".join(chunks)


def _thought_text_from_content(content: types.Content | None) -> str:
    """思考链：仅 thought=True（DeepSeek reasoning_content）。"""

    if content is None or content.parts is None:
        return ""
    chunks: list[str] = []
    for part in content.parts:
        if getattr(part, "thought", False) is not True:
            continue
        text = getattr(part, "text", None)
        if isinstance(text, str) and text != "":
            chunks.append(text)
    return "".join(chunks)


def _function_calls(content: types.Content | None) -> list[Any]:
    if content is None or content.parts is None:
        return []
    out: list[Any] = []
    for part in content.parts:
        fc = getattr(part, "function_call", None)
        if fc is not None:
            out.append(fc)
    return out


def _function_responses(content: types.Content | None) -> list[Any]:
    if content is None or content.parts is None:
        return []
    out: list[Any] = []
    for part in content.parts:
        fr = getattr(part, "function_response", None)
        if fr is not None:
            out.append(fr)
    return out


def _answer_delta_frame(buf: _TurnBuffer, text: str, *, is_partial: bool) -> SseFrame | None:
    """按到达顺序推正文；跳过 ADK 终包对已推 partial 的整段回放。"""

    if text == "":
        return None
    if not is_partial and buf.final_partial_seen:
        # ADK 终包是已推 partial 的整段回放，文本不能重复下发；
        # 但仍需发一个 delta="" 的空终帧，作为「本段流入结束」信号——
        # 否则前端轨迹不知道何段结束，只能等整轮 done 才收口，
        # 多工具回合 done 来得很晚，流式中途会长期残留「进行中」。
        return SseFrame(
            event="assistant_delta",
            data={
                "message_id": buf.assistant_message_id,
                "delta": "",
                "partial": False,
                "final": True,
                "elapsed_ms": round((time.monotonic() - buf.answer_started_at) * 1000)
                if buf.answer_started_at is not None
                else 0,
            },
        )
    if is_partial:
        buf.final_partial_seen = True
    buf.answer_streamed_in_bubble = True
    buf.had_answer_text = True
    buf.answer_parts.append(text)
    now = time.monotonic()
    if buf.answer_started_at is None:
        buf.answer_started_at = now
    return SseFrame(
        event="assistant_delta",
        data={
            "message_id": buf.assistant_message_id,
            "delta": text,
            "partial": is_partial,
            "elapsed_ms": round((now - buf.answer_started_at) * 1000),
        },
    )


def _thought_delta_frame(
    buf: _TurnBuffer,
    text: str,
    *,
    is_partial: bool,
    thinking_enabled: bool,
) -> SseFrame | None:
    """按到达顺序推思考；未开启或终包回放则不出帧。"""

    if text == "" or not thinking_enabled:
        return None
    if not is_partial and buf.final_thought_partial_seen:
        # 同正文：终包整段回放文本丢弃，但发 delta="" 空终帧通知前端本段流入结束，
        # 让轨迹账本按段收口，不必等到整轮 done。
        return SseFrame(
            event="thinking_delta",
            data={
                "message_id": buf.thinking_message_id,
                "delta": "",
                "partial": False,
                "final": True,
                "elapsed_ms": round((time.monotonic() - buf.thinking_started_at) * 1000)
                if buf.thinking_started_at is not None
                else 0,
            },
        )
    if is_partial:
        buf.final_thought_partial_seen = True
    now = time.monotonic()
    if buf.thinking_started_at is None:
        buf.thinking_started_at = now
    return SseFrame(
        event="thinking_delta",
        data={
            "message_id": buf.thinking_message_id,
            "delta": text,
            "partial": is_partial,
            "elapsed_ms": round((now - buf.thinking_started_at) * 1000),
        },
    )


def _begin_tool_cards(buf: _TurnBuffer) -> None:
    """工具卡出现前若本气泡已有正文，换新气泡承接后续文本。"""

    if not buf.answer_streamed_in_bubble:
        return
    buf.assistant_message_id = str(uuid4())
    buf.answer_streamed_in_bubble = False
    buf.final_partial_seen = False
    buf.answer_started_at = None
    # 新气泡后思考另起一段，避免工具后的推理叠进工具前的思考卡
    buf.thinking_message_id = str(uuid4())
    buf.final_thought_partial_seen = False
    buf.thinking_started_at = None


def _tool_start_frame(
    call_id: str, name: str, args: dict[str, Any]
) -> SseFrame:
    return SseFrame(
        event="tool_start",
        data={
            "tool_call_id": call_id,
            "name": name,
            "status": "pending",
            "arguments": args,
        },
    )


def tool_response_status(response: Any) -> str:
    """工具响应状态：error 为空串视为成功。

    run_python 的结果信封固定带 error 字段，成功时是空串；若按字段是否存在
    判断，会把成功卡显示成失败。
    """

    error_text = response.get("error") if isinstance(response, dict) else None
    return "error" if error_text not in (None, "") else "success"


def _tool_end_frame(
    *,
    metrics: RunMetrics,
    call_id: str,
    name: str,
    status: str,
    response: Any,
) -> SseFrame:
    duration_ms = metrics.tool_durations_ms.get(call_id, 0)
    error = response.get("error") if isinstance(response, dict) else None
    return SseFrame(
        event="tool_end",
        data={
            "tool_call_id": call_id,
            "name": name,
            "status": status,
            "duration_ms": duration_ms,
            "result": response,
            "error": error,
        },
    )


def _preview_text(text: str, limit: int = 80) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


async def _iter_runner_events(
    *,
    runner: Runner,
    user_id: str,
    session_id: str,
    new_message: types.Content,
    model: str,
    thinking_enabled: bool,
    metrics: RunMetrics,
    max_llm_calls: int = 0,
    abort_signal: asyncio.Event | None = None,
) -> AsyncIterator[SseFrame]:
    """把一次 Runner.run_async 转成有序 SSE 帧；abort_signal 置位即中止 ADK invocation。

    被中止的 invocation 不 rewind：DB 侧 AdkFramePersister 已把半句回答落库，若
    再让 ADK rewind 撤销同一轮事件，会造成两轨不一致（模型看不到那轮问答）。
    interrupted 标记由 is_interject 统一判定，是否延续旧任务交给模型看历史自行判断。
    """

    if model == "":
        raise ValueError("model 不能为空")
    run_config = RunConfig(streaming_mode=StreamingMode.SSE)
    # 助理级最大轮数：0 表示不限制；>0 时限制本回合的 LLM 调用次数
    if max_llm_calls > 0:
        run_config.max_llm_calls = max_llm_calls
    buf = _TurnBuffer()
    adk_seq = 0
    sse_seq = 0
    # ADK 节点失败会先入队一个带 error_code/error_message 的 Event 再抛异常。
    # 生产端两种报错都可能发生：异常由外层 try/except 转 error 帧，错误 Event
    # 过去却被这里跳过（后续即便不抛也会误发 done）。统一在此收口：见过错误
    # Event 就发 error 终态帧，并压掉末尾的 done，避免成功形状的静默失败。
    # 用户主动插话置位 abort_signal 时 ADK 也会报 INVOCATION_ABORTED：这种情况
    # 直接 break 走 done 收尾，不发 error（否则用户操作被弹成红框）。
    error_frame_emitted = False

    def _log_sse(frame: SseFrame) -> None:
        nonlocal sse_seq
        sse_seq += 1
        if frame.event == "assistant_delta":
            delta = frame.data["delta"]
            if not isinstance(delta, str):
                raise TypeError("assistant_delta.delta 必须是 str")
            logger.debug(
                "SSE出站 seq=%s session_id=%s event=%s message_id=%s partial=%s delta_len=%s preview=%s",
                sse_seq,
                session_id,
                frame.event,
                frame.data["message_id"],
                frame.data["partial"],
                len(delta),
                _preview_text(delta),
            )
            return
        if frame.event == "thinking_delta":
            delta = frame.data["delta"]
            if not isinstance(delta, str):
                raise TypeError("thinking_delta.delta 必须是 str")
            logger.debug(
                "SSE出站 seq=%s session_id=%s event=%s message_id=%s partial=%s delta_len=%s",
                sse_seq,
                session_id,
                frame.event,
                frame.data["message_id"],
                frame.data["partial"],
                len(delta),
            )
            return
        if frame.event in {"tool_start", "tool_end", "approval_pending"}:
            logger.debug(
                "SSE出站 seq=%s session_id=%s event=%s name=%s tool_call_id=%s",
                sse_seq,
                session_id,
                frame.event,
                frame.data.get("name") or frame.data.get("tool_name"),
                frame.data.get("tool_call_id"),
            )
            return
        logger.debug(
            "SSE出站 seq=%s session_id=%s event=%s",
            sse_seq,
            session_id,
            frame.event,
        )

    async for event in runner.run_async(
        user_id=user_id,
        session_id=session_id,
        new_message=new_message,
        run_config=run_config,
        abort_signal=abort_signal,
    ):
        adk_seq += 1
        # ADK 错误 Event 收口：节点失败时先入队带 error_code 的事件再抛异常。
        # 此前这里从不检查，错误事件被当普通事件跳过；若后续 ADK 只发事件不抛，
        # 就会误发 done。这里显式转成 error 终态帧，并压掉末尾的 done。
        event_error_code = getattr(event, "error_code", None)
        event_error_message = getattr(event, "error_message", None)
        if event_error_code and not error_frame_emitted:
            # 用户主动插话置位 abort_signal 时 ADK 报 INVOCATION_ABORTED。
            # break 立即跳出走 done 收尾：前端即时收到终态，不弹红框，
            # 队列里的插话消息也能立刻起新回合。由 chat_service 据 abort_signal
            # 给 done 打 interrupted，半句照常落库并标"已打断"。
            if abort_signal is not None and abort_signal.is_set():
                logger.info(
                    "用户中断的 ADK 错误事件已收口 session_id=%s code=%s",
                    session_id,
                    event_error_code,
                )
                # 把尚未补写回 ADK session 的半句写入：否则 ADK 历史里本轮只有
                # user 消息，下一轮模型会看到两条连续 user 而把插话当成补充要求，
                # 继续答上一个问题（DB 已落半句，两轨必须一致）。
                # 只取 answer_parts 的未落库尾部：已 append 过的正文不再重复写。
                full_text = "".join(buf.answer_parts)
                half_text = full_text[buf.answer_persisted_chars :]
                if half_text:
                    try:
                        adk_session = await runner.session_service.get_session(
                            app_name=APP_NAME, user_id=user_id, session_id=session_id
                        )
                        if adk_session is not None:
                            await runner.session_service.append_event(
                                session=adk_session,
                                event=Event(
                                    author=runner.agent.name,
                                    content=types.Content(
                                        role="model",
                                        parts=[types.Part(text=half_text)],
                                    ),
                                ),
                            )
                            # 补写成功才推进偏移：失败时保留未落库尾部，便于重试。
                            buf.answer_persisted_chars = len(full_text)
                            logger.info(
                                "插话半句已补写回 ADK session session_id=%s len=%s total=%s",
                                session_id,
                                len(half_text),
                                len(full_text),
                            )
                        else:
                            logger.warning(
                                "插话半句补写跳过：ADK session 不存在 session_id=%s",
                                session_id,
                            )
                    except Exception:  # noqa: BLE001 - 补写失败不阻断插话收尾
                        logger.exception(
                            "插话半句补写 ADK session 失败 session_id=%s", session_id
                        )
                # break 立即跳出走 done 收尾：前端即时收到终态，不弹红框，
                # 队列里的插话消息也能立刻起新回合。
                break
            readable = str(event_error_message or event_error_code)
            logger.error(
                "ADK 错误事件 session_id=%s code=%s message=%s",
                session_id,
                event_error_code,
                readable,
            )
            error_frame = SseFrame(event="error", data={"error": readable})
            _log_sse(error_frame)
            error_frame_emitted = True
            yield error_frame
            continue
        if error_frame_emitted:
            # 已发 error 终态，后续事件（含异常前的收尾帧）不再分发。
            continue
        calls = _function_calls(event.content)
        responses = _function_responses(event.content)
        inbound_text = _answer_text_from_content(event.content)
        inbound_thought = _thought_text_from_content(event.content)
        call_names = []
        for fc in calls:
            name = getattr(fc, "name", None)
            call_names.append(name if isinstance(name, str) else "?")
        if inbound_thought != "":
            logger.info(
                "ADK入站思考 seq=%s session_id=%s partial=%s calls=%s "
                "call_names=%s thought_len=%s",
                adk_seq,
                session_id,
                bool(event.partial),
                len(calls),
                call_names,
                len(inbound_thought),
            )
        else:
            logger.debug(
                "ADK入站 seq=%s session_id=%s partial=%s calls=%s call_names=%s "
                "responses=%s text_len=%s thought_len=%s text_preview=%s",
                adk_seq,
                session_id,
                bool(event.partial),
                len(calls),
                call_names,
                len(responses),
                len(inbound_text),
                len(inbound_thought),
                _preview_text(inbound_text) if inbound_text != "" else "",
            )
        if calls:
            is_partial = bool(event.partial)
            # 同帧可能同时带 thought + function_call；先出思考，不能被下面的 continue 丢掉
            thinking_frame = _thought_delta_frame(
                buf,
                inbound_thought,
                is_partial=is_partial,
                thinking_enabled=thinking_enabled,
            )
            if thinking_frame is not None:
                logger.info(
                    "工具同帧思考出站 session_id=%s thought_len=%s call_names=%s partial=%s",
                    session_id,
                    len(inbound_thought),
                    call_names,
                    is_partial,
                )
                _log_sse(thinking_frame)
                yield thinking_frame
            elif inbound_thought != "" and not thinking_enabled:
                logger.debug(
                    "已丢弃未开启思考的同帧 thought session_id=%s len=%s",
                    session_id,
                    len(inbound_thought),
                )
            # 同事件里若已有正文，先按时间线推出，再出工具卡
            inline = inbound_text
            answer_frame = _answer_delta_frame(buf, inline, is_partial=is_partial)
            if answer_frame is not None:
                _log_sse(answer_frame)
                yield answer_frame
            if is_partial:
                continue

            _begin_tool_cards(buf)

            for fc in calls:
                call_id = fc.id
                if not isinstance(call_id, str) or call_id == "":
                    raise ValueError("ADK function_call 缺少 id")
                name = fc.name
                if not isinstance(name, str) or name == "":
                    raise ValueError("ADK function_call 缺少 name")

                # ADK 人工确认请求：记录 confirmation_fc_id，发出审批卡
                if name == REQUEST_CONFIRMATION_FUNCTION_CALL_NAME:
                    if call_id in buf.seen_confirmation_fc_ids:
                        continue
                    args = fc.args
                    if not isinstance(args, dict):
                        raise TypeError("adk_request_confirmation.args 必须是 dict")
                    original = args.get("originalFunctionCall")
                    if not isinstance(original, dict):
                        raise ValueError("adk_request_confirmation 缺少 originalFunctionCall")
                    tool_call_id = original.get("id")
                    tool_name = original.get("name")
                    tool_args = original.get("args")
                    if not isinstance(tool_call_id, str) or tool_call_id == "":
                        raise ValueError("originalFunctionCall.id 无效")
                    if not isinstance(tool_name, str) or tool_name == "":
                        raise ValueError("originalFunctionCall.name 无效")
                    if tool_args is None:
                        tool_args = {}
                    if not isinstance(tool_args, dict):
                        raise TypeError("originalFunctionCall.args 必须是 dict")
                    # 卡片正文用工具实参；ADK toolConfirmation.hint 是内部英文提示，不给用户看
                    command_text = json.dumps(
                        {"tool": tool_name, "arguments": tool_args},
                        ensure_ascii=False,
                    )
                    buf.seen_confirmation_fc_ids.add(call_id)
                    buf.pending_tool_names[tool_call_id] = tool_name
                    buf.pending_tool_args[tool_call_id] = tool_args
                    if tool_call_id not in buf.seen_tool_call_ids:
                        buf.seen_tool_call_ids.add(tool_call_id)
                        start_frame = _tool_start_frame(tool_call_id, tool_name, tool_args)
                        _log_sse(start_frame)
                        yield start_frame
                    approval_frame = SseFrame(
                        event="approval_pending",
                        data={
                            "approval_id": call_id,
                            "confirmation_fc_id": call_id,
                            "tool_call_id": tool_call_id,
                            "tool_name": tool_name,
                            # ask_user 是澄清提问，卡片形态与通用 tool_confirmation 不同
                            "kind": (
                                "user_input"
                                if tool_name == ASK_USER_TOOL_NAME
                                else "tool_confirmation"
                            ),
                            "command": command_text,
                            "arguments": tool_args,
                        },
                    )
                    _log_sse(approval_frame)
                    yield approval_frame
                    continue

                if call_id in buf.seen_tool_call_ids:
                    continue
                args = fc.args
                if args is None:
                    args = {}
                if not isinstance(args, dict):
                    raise TypeError(f"function_call.args 必须是 dict: {name}")
                buf.seen_tool_call_ids.add(call_id)
                buf.pending_tool_names[call_id] = name
                buf.pending_tool_args[call_id] = args
                start_frame = _tool_start_frame(call_id, name, args)
                _log_sse(start_frame)
                yield start_frame
            continue

        if responses and event.partial:
            continue
        for fr in responses:
            call_id = fr.id
            if not isinstance(call_id, str) or call_id == "":
                raise ValueError("ADK function_response 缺少 id")
            if call_id in buf.seen_tool_response_ids:
                continue
            name = fr.name
            if name == REQUEST_CONFIRMATION_FUNCTION_CALL_NAME:
                continue
            # 等待审批时 ADK 会先回 error 响应；真正执行后再回结果。同 id 允许第二次。
            response = fr.response
            if (
                isinstance(response, dict)
                and response.get("error")
                == "This tool call requires confirmation, please approve or reject."
            ):
                continue
            buf.seen_tool_response_ids.add(call_id)
            if not isinstance(name, str) or name == "":
                pending_name = buf.pending_tool_names.get(call_id)
                if not isinstance(pending_name, str) or pending_name == "":
                    raise ValueError(f"function_response 缺少 name: {call_id}")
                name = pending_name
            # 工具结果用空字符串表示成功时不能当成失败：run_python 的
            # 信封固定带 error 字段，成功为空串。
            status = tool_response_status(response)
            end_frame = _tool_end_frame(
                metrics=metrics,
                call_id=call_id,
                name=name,
                status=status,
                response=response,
            )
            _log_sse(end_frame)
            yield end_frame

        is_partial = bool(event.partial)
        # 仅用户开启思考时推 thinking_delta；未开启则丢弃 thought，避免前端出现思考气泡
        thinking_frame = _thought_delta_frame(
            buf,
            inbound_thought,
            is_partial=is_partial,
            thinking_enabled=thinking_enabled,
        )
        if thinking_frame is not None:
            _log_sse(thinking_frame)
            yield thinking_frame
        elif inbound_thought != "" and not thinking_enabled:
            logger.debug(
                "已丢弃未开启思考的 thought 片段 session_id=%s len=%s",
                session_id,
                len(inbound_thought),
            )

        text = inbound_text
        answer_frame = _answer_delta_frame(buf, text, is_partial=is_partial)
        if answer_frame is not None:
            _log_sse(answer_frame)
            yield answer_frame

    if error_frame_emitted:
        # 已由 ADK 错误 Event 发出 error 终态，不能再发 done：
        # 否则订阅侧看到成功形状的终态，错误被掩盖。
        logger.info("ADK 错误事件已收口，跳过 done 帧 session_id=%s", session_id)
        return
    done_frame = SseFrame(
        event="done",
        data={
            "session_id": session_id,
            "assistant_message": {
                "id": buf.assistant_message_id,
                "content": "",
                "created_at": "",
            },
            "tool_calls": [],
            "usage": metrics.usage(),
            "duration_ms": metrics.duration_ms,
            "first_token_ms": metrics.first_token_ms,
            "iterations": 1,
            "had_final_text": buf.had_answer_text,
        },
    )
    _log_sse(done_frame)
    yield done_frame


def _user_content_with_images(
    user_text: str, image_parts: list[tuple[bytes, str]] | None
) -> types.Content:
    """组装用户多模态 Content：正文 + 图片 bytes。"""

    parts: list[types.Part] = []
    if user_text != "":
        parts.append(types.Part.from_text(text=user_text))
    if image_parts is not None:
        for raw, mime_type in image_parts:
            if not isinstance(raw, (bytes, bytearray)) or len(raw) == 0:
                raise ValueError("图片附件内容为空")
            if not isinstance(mime_type, str) or mime_type == "":
                raise ValueError("图片附件缺少 mime_type")
            parts.append(types.Part.from_bytes(data=bytes(raw), mime_type=mime_type))
    if len(parts) == 0:
        raise ValueError("用户消息不能既无正文又无附件")
    return types.Content(role="user", parts=parts)


async def stream_adk_turn(
    *,
    session_id: str,
    user_id: str,
    user_text: str,
    provider_id: str,
    model: str,
    base_url: str,
    api_key: str,
    session_service: BaseSessionService,
    agent_name: str,
    agent_description: str,
    persona_instruction: str,
    thinking_enabled: bool,
    extra_tools: list[Any] | None = None,
    llm_timeout_seconds: int = 120,
    confirm_tool_names: set[str] | None = None,
    model_prefix: str = "",
    provider_extra_body: dict[str, Any] | None = None,
    disallowed_tool_names: set[str] | None = None,
    # 命中的审批规则动作（wire 名 → action）：闸门据此绕过会话信任
    rule_actions: dict[str, str] | None = None,
    max_turns: int = 0,
    image_parts: list[tuple[bytes, str]] | None = None,
    knowledge_scope: KnowledgeScope | None = None,
    skills: list[Any],
    builtin_tools: list[str] = all_builtin_tool_names(),
    include_followups: bool = True,
    abort_signal: asyncio.Event | None = None,
    max_tool_result_chars: int | None = None,
    context_compaction_threshold: int | None = None,
) -> AsyncIterator[SseFrame]:
    """跑一轮用户对话；可附带图片多模态 parts；abort_signal 置位即中止本轮。"""

    agent = build_chat_agent(
        provider_id=provider_id,
        model=model,
        base_url=base_url,
        api_key=api_key,
        agent_name=agent_name,
        agent_description=agent_description,
        persona_instruction=persona_instruction,
        thinking_enabled=thinking_enabled,
        extra_tools=extra_tools,
        llm_timeout_seconds=llm_timeout_seconds,
        confirm_tool_names=confirm_tool_names,
        model_prefix=model_prefix,
        provider_extra_body=provider_extra_body,
        disallowed_tool_names=disallowed_tool_names,
        rule_actions=rule_actions,
        max_turns=max_turns,
        knowledge_scope=knowledge_scope,
        skills=skills,
        builtin_tools=builtin_tools,
        include_followups=include_followups,
    )
    runner, metrics = build_runner_with_plugins(
        app_name=APP_NAME,
        root=agent,
        session_service=session_service,
        context_compaction_threshold=context_compaction_threshold,
        max_tool_result_chars=max_tool_result_chars,
    )
    existing = await session_service.get_session(
        app_name=APP_NAME, user_id=user_id, session_id=session_id
    )
    if existing is None:
        await session_service.create_session(
            app_name=APP_NAME, user_id=user_id, session_id=session_id
        )
        logger.info("创建 ADK session session_id=%s user_id=%s", session_id, user_id)

    message = _user_content_with_images(user_text, image_parts)
    logger.info(
        "ADK 用户消息 parts session_id=%s text_len=%s image_count=%s",
        session_id,
        len(user_text),
        0 if image_parts is None else len(image_parts),
    )
    try:
        async for frame in _iter_runner_events(
            runner=runner,
            user_id=user_id,
            session_id=session_id,
            new_message=message,
            model=model,
            thinking_enabled=thinking_enabled,
            metrics=metrics,
            max_llm_calls=max_turns,
            abort_signal=abort_signal,
        ):
            yield frame
    finally:
        # Runner.close() 是唯一会关闭 toolset（MCP session manager）的路径
        await runner.close()


async def stream_adk_confirmation(
    *,
    session_id: str,
    user_id: str,
    confirmation_fc_id: str,
    tool_call_id: str,
    confirmed: bool,
    provider_id: str,
    model: str,
    base_url: str,
    api_key: str,
    session_service: BaseSessionService,
    agent_name: str,
    agent_description: str,
    persona_instruction: str,
    thinking_enabled: bool,
    extra_tools: list[Any] | None = None,
    llm_timeout_seconds: int = 120,
    confirm_tool_names: set[str] | None = None,
    model_prefix: str = "",
    provider_extra_body: dict[str, Any] | None = None,
    disallowed_tool_names: set[str] | None = None,
    # 命中的审批规则动作（wire 名 → action）：闸门据此绕过会话信任
    rule_actions: dict[str, str] | None = None,
    max_turns: int = 0,
    knowledge_scope: KnowledgeScope | None = None,
    skills: list[Any],
    builtin_tools: list[str] = all_builtin_tool_names(),
    answer: dict[str, Any] | None = None,
    trust_scope: str | None = None,
    max_tool_result_chars: int | None = None,
    context_compaction_threshold: int | None = None,
) -> AsyncIterator[SseFrame]:
    """用 ADK FunctionResponse 恢复被确认闸门拦住的回合。

    answer 是澄清提问（ask_user）的用户回答，经 ToolConfirmation.payload
    回流给工具本体；普通审批不带 answer。
    trust_scope 是免审范围（"tool" 仅此工具 / "all" 所有工具）：标志搭 payload
    通道进闸门（ToolConfirmation 只接受 confirmed/payload 两个字段），闸门写会话级免审。
    """

    if tool_call_id == "":
        raise ValueError("tool_call_id 不能为空")
    agent = build_chat_agent(
        provider_id=provider_id,
        model=model,
        base_url=base_url,
        api_key=api_key,
        agent_name=agent_name,
        agent_description=agent_description,
        persona_instruction=persona_instruction,
        thinking_enabled=thinking_enabled,
        extra_tools=extra_tools,
        llm_timeout_seconds=llm_timeout_seconds,
        confirm_tool_names=confirm_tool_names,
        model_prefix=model_prefix,
        provider_extra_body=provider_extra_body,
        disallowed_tool_names=disallowed_tool_names,
        rule_actions=rule_actions,
        max_turns=max_turns,
        knowledge_scope=knowledge_scope,
        skills=skills,
        builtin_tools=builtin_tools,
    )
    runner, metrics = build_runner_with_plugins(
        app_name=APP_NAME,
        root=agent,
        session_service=session_service,
        context_compaction_threshold=context_compaction_threshold,
        max_tool_result_chars=max_tool_result_chars,
        seeded_tool_started_at={tool_call_id: time.monotonic()},
    )
    existing = await session_service.get_session(
        app_name=APP_NAME, user_id=user_id, session_id=session_id
    )
    if existing is None:
        raise LookupError(f"ADK session 不存在: {session_id}")

    # ToolConfirmation 只接受 confirmed/payload 等声明字段（extra=forbid），
    # 用户回答放 payload——ADK 原生的「继续流程所需数据」通道
    response: dict[str, Any] = {"confirmed": confirmed}
    if answer is not None:
        response["payload"] = answer
    if trust_scope in ("tool", "all") and answer is None:
        # 只在普通审批（无 answer）时携带：ask_user 的答案 schema 会拒绝多余键，
        # 且提问卡本来就没有免审选项
        response["payload"] = {"trust_session": trust_scope}
    message = types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    id=confirmation_fc_id,
                    name=REQUEST_CONFIRMATION_FUNCTION_CALL_NAME,
                    response=response,
                )
            )
        ],
    )
    logger.info(
        "恢复审批 session_id=%s confirmation_fc_id=%s tool_call_id=%s confirmed=%s has_answer=%s",
        session_id,
        confirmation_fc_id,
        tool_call_id,
        confirmed,
        answer is not None,
    )
    try:
        async for frame in _iter_runner_events(
            runner=runner,
            user_id=user_id,
            session_id=session_id,
            new_message=message,
            model=model,
            thinking_enabled=thinking_enabled,
            metrics=metrics,
            max_llm_calls=max_turns,
        ):
            yield frame
    finally:
        # Runner.close() 是唯一会关闭 toolset（MCP session manager）的路径
        await runner.close()


def frame_to_sse(frame: SseFrame) -> str:
    """编码为 SSE 文本。"""

    return f"event: {frame.event}\ndata: {json.dumps(frame.data, ensure_ascii=False)}\n\n"
