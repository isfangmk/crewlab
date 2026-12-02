"""协作拓扑：用 ADK 原生代理模式表达多智能体协作关系。

ADK 2.15 的多智能体只有三种原生语义，全部由代理自身的 `mode` 决定：

- `single_turn`：父代理把它包成工具，一次调用一次执行，适合并行分工。
- `task`：父代理把它包成带 `finish_task` 的工具，适合需要多轮收口的子任务。
- `chat`：走 `transfer_to_agent` 转移，适合接管式对话。

两种组队方式，都用 ADK 官方入口，不自造调度循环：

- **静态组队**：构造协调者时把角色代理放进 `sub_agents`，ADK 在
  `model_post_init` 里按 mode 包装成委派工具。
- **动态组队**：工具里用 `tool_context.run_node(agent, input)` 直接执行
  角色代理；`run_node` 接受任意 `BaseAgent`，无需预挂载。

并行由 ADK 的批执行器负责：同一轮多个 function call 用 `asyncio.gather`
并发执行，所以协调者一次发起多个 `single_turn` 委派即真并行。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Literal

from google.adk.agents import LlmAgent

from app.adk_runtime.naming import adk_identifier, encode_adk_name

logger = logging.getLogger(__name__)

# 协作模式 → ADK 代理 mode 的映射
RoleMode = Literal["parallel", "serial", "interactive"]
_ADK_MODES: dict[RoleMode, str] = {
    "parallel": "single_turn",
    "serial": "task",
    "interactive": "chat",
}


@dataclass(frozen=True)
class RoleSpec:
    """一个协作角色的声明。

    role 是业务角色名（如「日志分析员」），会展示给用户；
    mode 决定 ADK 侧的委派语义；instruction 是该角色的职责边界；
    task 是派给该角色的具体任务（缺省时用整队任务）。
    """

    role: str
    instruction: str
    mode: RoleMode = "parallel"
    agent_id: str = ""
    tools: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    task: str = ""


@dataclass
class CollaborationTopology:
    """一次协作的代理拓扑：协调者 + 若干角色代理。"""

    coordinator: LlmAgent
    roles: list[LlmAgent] = field(default_factory=list)
    mode_by_role: dict[str, str] = field(default_factory=dict)

    def adk_modes(self) -> dict[str, str]:
        """角色名 → ADK mode，供日志与前端展示并行/串行语义。"""
        return dict(self.mode_by_role)


def adk_mode_for(role_mode: str) -> str:
    """业务角色模式 → ADK 代理 mode。未知模式显式失败。"""
    adk_mode = _ADK_MODES.get(role_mode)  # pyright: ignore[reportArgumentType]
    if adk_mode is None:
        raise ValueError(f"未知的协作模式：{role_mode}")
    return adk_mode


def role_agent_name(collaboration_id: str, role: str) -> str:
    """角色代理的 ADK 名：同一协作内同名角色唯一，跨协作互不冲突。

    角色名用可逆编码写入，中文角色名不会在代理名里丢失信息。
    """
    return (
        f"collab_{adk_identifier(collaboration_id)}"
        f"_role_{encode_adk_name(role)}"
    )


def build_role_agent(
    spec: RoleSpec,
    *,
    collaboration_id: str,
    name: str,
    description: str,
    model: Any,
    tools: list[Any],
    instruction_prefix: str,
) -> LlmAgent:
    """按角色声明装配一个 ADK 代理。

    代理 mode 由角色模式决定：parallel→single_turn（可与兄弟并行），
    serial→task（自带 finish_task 收口），interactive→chat（可接管对话）。
    """
    adk_mode = adk_mode_for(spec.mode)
    instruction = f"{instruction_prefix}\n\n{spec.instruction}".strip()
    agent = LlmAgent(
        name=name,
        model=model,
        description=description,
        instruction=instruction,
        mode=adk_mode,  # pyright: ignore[reportArgumentType] — 上面已校验字面量
        tools=tools,
    )
    logger.info(
        "装配角色代理 collaboration_id=%s role=%s adk_mode=%s tools=%s",
        collaboration_id,
        spec.role,
        adk_mode,
        len(tools),
    )
    return agent
