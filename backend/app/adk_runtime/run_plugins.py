"""把四个横切关注点收进 ADK 插件，覆盖所有 Runner 路径。

之前工具错误兜底、工具结果截断挂在 agent 级回调上（只有 build_chat_agent 的产物有），
用量与耗时则在 stream_bridge / headless 两个事件循环里各手写一份。这里用 ADK 官方
BasePlugin 在 App 层统一收口，任何 Runner（对话、审批续跑、headless、工作流）只要经
build_runner_with_plugins 构造就自动具备同一套行为。

指标存在进程内 RunMetrics，不写 session.state（state 会持久化到会话，不能拿来放统计）。
每个回合新建 App/Runner 时一并新建 metrics，由调用方读走填 SSE 帧与观测记录。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from google.adk.apps import App
from google.adk.runners import InMemoryRunner, Runner
from google.adk.sessions import BaseSessionService

from app.adk_runtime.context_compaction import build_events_compaction_config
from app.adk_runtime.repeat_tool_guard import RepeatToolGuardPlugin
from app.adk_runtime.tool_result_budget import build_after_tool_callback
from app.adk_runtime.usage import usage_from_event
from google.adk.plugins import BasePlugin

logger = logging.getLogger(__name__)


@dataclass
class RunMetrics:
    """一次 ADK invocation 的用量与耗时；初值 None，禁止假 0。"""

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    first_token_ms: int | None = None
    duration_ms: int | None = None
    tool_durations_ms: dict[str, int] = field(default_factory=dict)
    # 审批续跑：决策时刻作为工具耗时起点（新 Runner 没有 function_call 事件）
    seeded_tool_started_at: dict[str, float] = field(default_factory=dict)

    def usage(self) -> dict[str, int | None]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
        }


class ToolErrorPlugin(BasePlugin):
    """工具抛错转错误结果：带原因回给模型、可重试，不打断本轮。

    ADK 只对 MCP 工具内置异常兜底；非 MCP 工具抛错会冒泡终止整个 agent 回合。
    这里挂 App 级插件，覆盖所有工具与所有执行路径。返回值必须是普通 dict，
    不能改成抛错或 ADK error Event——否则 SSE 终帧从 tool_end 变成 error。
    """

    def __init__(self) -> None:
        super().__init__(name="tool_error_fallback")

    async def on_tool_error_callback(
        self, *, tool: Any, tool_args: dict[str, Any], tool_context: Any, error: Exception
    ) -> dict[str, Any]:
        name = getattr(tool, "name", "") or "工具"
        reason = str(error) or type(error).__name__
        logger.warning("工具执行失败 name=%s err=%s", name, error)
        return {
            "error": (
                f"工具 {name} 执行失败：{reason}。"
                "请按报错原因修正参数后重试，或改用其他线索继续。"
            )
        }


class ToolResultBudgetPlugin(BasePlugin):
    """工具结果收敛：先去重 MCP 信封，再逐字符串截断到上限。

    顺序是语义的一部分：先 dedupe 再 cap，否则浪费预算并改变 result_chars 口径。
    """

    def __init__(self, max_chars: int | None = None) -> None:
        super().__init__(name="tool_result_budget")
        # 复用既有单一实现（去重 + 逐字符串截断 + 日志），避免插件里再抄一份。
        self._after = build_after_tool_callback(max_chars)

    async def after_tool_callback(
        self,
        *,
        tool: Any,
        tool_args: dict[str, Any],
        tool_context: Any,
        result: dict[str, Any],
    ) -> dict[str, Any]:
        return await self._after(tool, tool_args, tool_context, result)


class UsageTimingPlugin(BasePlugin):
    """用量、首字时延、工具耗时、回合耗时：只读事件，不改事件。

    on_event_callback 必须返回 None；返回非 None 会短路后续插件与 agent 回调。
    """

    def __init__(self, metrics: RunMetrics) -> None:
        super().__init__(name="usage_timing")
        self._metrics = metrics
        self._started: float | None = None
        self._tool_started: dict[str, float] = dict(metrics.seeded_tool_started_at)

    def seed_tool_started_at(self, call_id: str, started_at: float) -> None:
        """审批续跑补种工具起点：新 invocation 看不到原 function_call。"""
        self._tool_started[call_id] = started_at

    async def before_run_callback(self, *, invocation_context: Any) -> None:
        self._started = time.monotonic()
        return None

    async def after_run_callback(self, *, invocation_context: Any) -> None:
        if self._started is not None:
            self._metrics.duration_ms = int((time.monotonic() - self._started) * 1000)
        self._tool_started.clear()

    async def on_event_callback(self, *, invocation_context: Any, event: Any) -> None:
        piece = usage_from_event(event)
        if piece is not None:
            prompt, completion, total = piece
            metrics = self._metrics
            if prompt is not None:
                metrics.prompt_tokens = (metrics.prompt_tokens or 0) + prompt
            if completion is not None:
                metrics.completion_tokens = (metrics.completion_tokens or 0) + completion
            if total is not None:
                metrics.total_tokens = (metrics.total_tokens or 0) + total

        content = getattr(event, "content", None)
        parts = getattr(content, "parts", None) or ()
        for part in parts:
            function_call = getattr(part, "function_call", None)
            if function_call is not None:
                call_id = getattr(function_call, "id", None)
                if isinstance(call_id, str) and call_id != "":
                    self._tool_started[call_id] = time.monotonic()
                continue
            function_response = getattr(part, "function_response", None)
            if function_response is not None:
                call_id = getattr(function_response, "id", None)
                if isinstance(call_id, str) and call_id in self._tool_started:
                    started = self._tool_started.pop(call_id)
                    self._metrics.tool_durations_ms[call_id] = int(
                        (time.monotonic() - started) * 1000
                    )
                continue
            text = getattr(part, "text", None)
            if (
                isinstance(text, str)
                and text != ""
                and getattr(part, "thought", False) is not True
                and self._metrics.first_token_ms is None
                and self._started is not None
            ):
                self._metrics.first_token_ms = int((time.monotonic() - self._started) * 1000)
        return None


def build_runner_with_plugins(
    *,
    app_name: str,
    root: Any,
    session_service: BaseSessionService | None = None,
    context_compaction_threshold: int | None = None,
    max_tool_result_chars: int | None = None,
    in_memory: bool = False,
    seeded_tool_started_at: dict[str, float] | None = None,
) -> tuple[Any, RunMetrics]:
    """构造带统一插件的 Runner，返回 (runner, metrics)。

    对话/工作流路径传 session_service 走 Runner；headless 路径 in_memory=True 走
    InMemoryRunner。两者都通过 App(plugins=...) 装配（Runner 的 plugins 参数已废弃）。
    """
    metrics = RunMetrics()
    if seeded_tool_started_at:
        metrics.seeded_tool_started_at.update(seeded_tool_started_at)
    app = App(
        name=app_name,
        root_agent=root,
        plugins=[
            ToolErrorPlugin(),
            ToolResultBudgetPlugin(max_tool_result_chars),
            RepeatToolGuardPlugin(threshold=3),
            UsageTimingPlugin(metrics),
        ],
        events_compaction_config=build_events_compaction_config(
            context_compaction_threshold
        ),
    )
    if in_memory:
        return InMemoryRunner(app=app, app_name=app_name), metrics
    if session_service is None:
        raise ValueError("非内存 Runner 必须提供 session_service")
    return Runner(app=app, session_service=session_service), metrics
