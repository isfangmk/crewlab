"""协作装配上下文：把运行期才知道的信息传给 delegate_task 工具。

delegate_task 需要三样静态注册表给不了的东西：协作标识、角色代理用的模型、
角色可用的工具工厂。装配层（agent_factory）构造这个对象，工具层只读。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class CollaborationContext:
    """delegate_task 的装配上下文。"""

    collaboration_id: str
    model: Any
    tool_factory: Callable[[Any], list[Any]]
    role_instruction_prefix: str = "你是协作团队的一员，负责分工范围内的任务并给出结论。"
