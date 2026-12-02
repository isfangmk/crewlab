"""重复工具调用熔断：拦截模型对同一工具用相同参数反复调用、拿相同结果原地打转。

ADK 核心的 while True 只认 final response / abort，不检测重复工具调用；唯一原生
重复检测在 model_consult 的 ForceEscalationPlugin，但它只强制咨询、不拦截执行。
这里用 App 级 plugin 的 before_tool_callback 短路（返回 dict 即拦截，官方语义），
计数按 (invocation_id, 工具名+参数签名) 存在实例内存，per-invocation 隔离，
不写 session.state——Runner 每回合新建，计数天然随回合重置。

计数在 before 阶段累加：ADK 的 plugin after 回调遇到第一个非 None 返回值即短路
（ToolResultBudgetPlugin 总返回结果），after 不可靠；before 每次调用必经。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from google.adk.plugins import BasePlugin

logger = logging.getLogger(__name__)


def _signature(name: str, args: dict[str, Any]) -> str:
    try:
        rendered = json.dumps(args or {}, sort_keys=True, default=str)
    except (TypeError, ValueError):
        rendered = str(args)
    return f"{name}:{rendered}"


class RepeatToolGuardPlugin(BasePlugin):
    """同一工具 + 相同参数连续调用达到阈值即短路，返回提示让模型换策略。

    放行前 threshold 次，第 threshold+1 次起拦截；参数不同视为不同查询，不互相计数。
    """

    def __init__(self, threshold: int = 3) -> None:
        super().__init__(name="repeat_tool_guard")
        self._threshold = threshold
        self._counts: dict[tuple[str, str], int] = {}

    @staticmethod
    def _key(tool_context: Any, signature: str) -> tuple[str, str]:
        invocation_id = str(getattr(tool_context, "invocation_id", "") or "")
        return (invocation_id, signature)

    async def before_tool_callback(
        self, *, tool: Any, tool_args: dict[str, Any], tool_context: Any
    ) -> dict[str, Any] | None:
        name = getattr(tool, "name", "") or "工具"
        key = self._key(tool_context, _signature(name, tool_args))
        count = self._counts.get(key, 0) + 1
        self._counts[key] = count
        if count <= self._threshold:
            return None
        logger.warning(
            "重复工具调用已拦截 name=%s count=%s invocation=%s",
            name,
            count,
            key[0],
        )
        return {
            "error": (
                f"工具 {name} 已用相同参数连续调用 {count} 次且结果重复，本次调用已跳过。"
                "请换查询条件或工具，或基于已有结果直接给结论，不要再重复相同调用。"
            )
        }
