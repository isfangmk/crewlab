"""协作工具：协调者按需组建与调度多智能体协作。

工具挂在根代理上，让模型在对话中自行决定何时组队、派谁、并行还是串行。
执行完全交给 ADK：

- 静态组队：角色代理以 `single_turn`/`task`/`chat` 模式挂进协调者的
  `sub_agents`，ADK 在 `model_post_init` 里按 mode 包装成委派工具。
- 动态组队：工具内用 `tool_context.run_node(agent, input)` 直接执行角色
  代理；`run_node` 接受任意 `BaseAgent`，无需预挂载。

并行由 ADK 的批执行器负责：同一轮多个 function call 用 `asyncio.gather`
并发执行，协调者一次发起多个委派即真并行。
本模块不实现任何调度循环。
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.tools.function_tool import FunctionTool

from app.adk_runtime.collaboration import (
    CollaborationTopology,
    RoleSpec,
    adk_mode_for,
    build_role_agent,
    role_agent_name,
)

logger = logging.getLogger(__name__)

_DELEGATE_TOOL_NAME = "delegate_task"


def parse_role_specs(members_json: str) -> list[RoleSpec]:
    """解析成员声明 JSON。

    每项形如 {"role","instruction","mode","agent_id"}；mode 缺省为 parallel。
    非法声明直接抛错，让模型看到明确原因后自行修正重试。
    """
    try:
        raw = json.loads(members_json or "[]")
    except ValueError as exc:
        raise ValueError(f"成员声明不是合法 JSON：{exc}") from exc
    if not isinstance(raw, list):
        raise ValueError("成员声明必须是数组")
    specs: list[RoleSpec] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("成员声明的每一项必须是对象")
        role = str(item.get("role", "")).strip()
        if role == "":
            raise ValueError("成员声明缺少 role")
        mode = str(item.get("mode", "parallel")).strip()
        try:
            adk_mode_for(mode)  # 校验模式，非法即抛错
        except ValueError as exc:
            raise ValueError(f"成员 {role} 的 mode 非法：{mode}") from exc
        specs.append(
            RoleSpec(
                role=role,
                instruction=str(item.get("instruction", "")).strip(),
                mode=mode,  # pyright: ignore[reportArgumentType] — 上面已校验
                agent_id=str(item.get("agent_id", "")).strip(),
                task=str(item.get("task", "")).strip(),
            )
        )
    return specs


def build_collaboration_agents(
    specs: list[RoleSpec],
    *,
    collaboration_id: str,
    model: Any,
    tool_factory: Any,
    role_instruction_prefix: str,
) -> list[LlmAgent]:
    """把角色声明装配成 ADK 代理列表。

    tool_factory 接受角色声明，返回该角色可用的工具列表；返回空列表表示
    该角色不挂任何工具（纯推理角色）。
    """
    agents: list[LlmAgent] = []
    seen: set[str] = set()
    for spec in specs:
        if spec.role in seen:
            raise ValueError(f"角色名重复：{spec.role}")
        seen.add(spec.role)
        agents.append(
            build_role_agent(
                spec,
                collaboration_id=collaboration_id,
                name=role_agent_name(collaboration_id, spec.role),
                description=(
                    f"{spec.role}：{spec.instruction}" if spec.instruction else spec.role
                ),
                model=model,
                tools=tool_factory(spec),
                instruction_prefix=role_instruction_prefix,
            )
        )
    return agents


def attach_collaboration(
    coordinator: LlmAgent,
    specs: list[RoleSpec],
    *,
    collaboration_id: str,
    model: Any,
    tool_factory: Any,
    role_instruction_prefix: str,
) -> CollaborationTopology:
    """把角色代理挂到协调者上，返回拓扑描述。

    挂载必须发生在代理构造之前或构造时——ADK 在 `model_post_init` 里
    按 sub_agents 的 mode 包装委派工具，构造后再改 sub_agents 不会补包装。
    """
    agents = build_collaboration_agents(
        specs,
        collaboration_id=collaboration_id,
        model=model,
        tool_factory=tool_factory,
        role_instruction_prefix=role_instruction_prefix,
    )
    logger.info(
        "协作挂载 collaboration_id=%s 角色=%s",
        collaboration_id,
        [spec.role for spec in specs],
    )
    return CollaborationTopology(
        coordinator=coordinator,
        roles=agents,
        mode_by_role={spec.role: spec.mode for spec in specs},
    )


async def run_role_agent(
    tool_context: Any,
    agent: LlmAgent,
    task: str,
) -> Any:
    """用 ADK 的 run_node 执行一个角色代理，返回其输出。

    run_node 会把子代理事件挂到独立的分支上（use_sub_branch=True），
    子代理之间互不可见，避免上下文互相污染。
    """
    logger.info("动态执行角色代理 agent=%s task_len=%s", agent.name, len(task))
    result = await tool_context.run_node(
        agent,
        node_input=task,
        use_sub_branch=True,
    )
    logger.info("角色代理执行完成 agent=%s", agent.name)
    return result


def make_delegate_tool(
    *,
    collaboration_id: str,
    model: Any,
    tool_factory: Any,
    role_instruction_prefix: str,
) -> Any:
    """构造「委派子任务」工具：模型声明成员，工具即时组装并执行。

    这是动态组队的入口：成员无需预先挂在协调者上，工具按模型给的声明
    现场装配代理，再用 ADK 的 run_node 执行。
    """

    async def delegate_task(
        members_json: str,
        task: str,
        tool_context: Any = None,
    ) -> dict[str, Any]:
        """组建子代理团队并执行给定任务，返回各成员的结论。

        members_json：成员声明数组，每项 {"role","instruction","mode","task"}。
          role 是角色名；instruction 写清该成员的职责边界；
          mode 取 parallel（可与其他成员并行）/ serial（需多轮收口）；
          task 是派给该成员的具体任务，缺省时用下面的整队任务。
        task：要交给团队完成的任务描述。
        """
        if tool_context is None:
            raise ValueError("缺少工具上下文，无法执行委派")
        specs = parse_role_specs(members_json)
        if not specs:
            raise ValueError("members_json 不能为空")
        if task.strip() == "":
            raise ValueError("task 不能为空")
        agents = build_collaboration_agents(
            specs,
            collaboration_id=collaboration_id,
            model=model,
            tool_factory=tool_factory,
            role_instruction_prefix=role_instruction_prefix,
        )
        results = await _run_roles(tool_context, specs, agents, task)
        return {"results": results}

    delegate_task.__name__ = _DELEGATE_TOOL_NAME
    delegate_task.__doc__ = delegate_task.__doc__
    return FunctionTool(delegate_task)


async def _run_roles(
    tool_context: Any,
    specs: list[RoleSpec],
    agents: list[LlmAgent],
    task: str,
) -> list[dict[str, str]]:
    """执行角色代理：parallel 角色并发，serial 角色按序。

    并发用 asyncio.gather —— 与 ADK 批执行器同一套并发原语，
    保证多个 parallel 角色在同一轮里真正并行推进。
    """
    parallel_idx = [
        idx for idx, spec in enumerate(specs) if spec.mode == "parallel"
    ]
    serial_idx = [idx for idx, spec in enumerate(specs) if spec.mode != "parallel"]
    results: list[dict[str, str] | None] = [None] * len(specs)

    if parallel_idx:
        outputs = await asyncio.gather(
            *(
                run_role_agent(tool_context, agents[idx], _role_task(specs[idx], task))
                for idx in parallel_idx
            )
        )
        for idx, output in zip(parallel_idx, outputs):
            results[idx] = {"role": specs[idx].role, "output": _as_text(output)}

    for idx in serial_idx:
        output = await run_role_agent(tool_context, agents[idx], _role_task(specs[idx], task))
        results[idx] = {"role": specs[idx].role, "output": _as_text(output)}

    return [item for item in results if item is not None]


def _role_task(spec: RoleSpec, team_task: str) -> str:
    """角色收到的任务：成员自带 task 时用它，否则用整队任务。"""

    return spec.task if spec.task != "" else team_task


def _as_text(output: Any) -> str:
    """把子代理输出归一成文本：字符串直接取，其余取 repr 便于排查。"""
    if isinstance(output, str):
        return output
    if output is None:
        return ""
    return str(output)
