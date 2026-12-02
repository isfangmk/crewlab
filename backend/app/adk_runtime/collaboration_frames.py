"""协作帧投影：把 ADK 事件转成前端可渲染的协作帧。

前端要回答四个问题：谁被派了什么、谁在跑、谁做完了、结论是什么。
这些信号全部来自 ADK 事件流本身，投影器只做翻译，不另起一套调度：

- 协调者调用 `delegate_task`：成员声明里带着角色名、职责与任务，
  投影器据此派发「谁去做什么」。
- 子代理事件：author 是子代理名，正文、思考、工具调用都是它的。
- 子代理收口：ADK 在该代理的终态事件上置 `is_final_response`，
  投影器据此标记该路完成并结算耗时。
- 协调者收到 `delegate_task` 的函数结果：一句话宣布整队收口，
  若带错误则把未完成的成员标记为失败。

统一投影成 `agent_dispatch` / `agent_delta` / `agent_thinking` /
`agent_tool` / `agent_done` 五类帧，前端据此渲染协作面板。
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from app.adk_runtime.naming import decode_adk_name

logger = logging.getLogger(__name__)

# 协作帧事件名
DISPATCH_EVENT = "agent_dispatch"
DELTA_EVENT = "agent_delta"
THINKING_EVENT = "agent_thinking"
TOOL_EVENT = "agent_tool"
DONE_EVENT = "agent_done"

# 委派工具名：协调者通过它组队
DELEGATE_TOOL_NAME = "delegate_task"

# 角色代理名里的角色段标记
_ROLE_MARKER = "_role_"


@dataclass
class CollaborationFrame:
    """一条协作帧。"""

    event: str
    data: dict[str, Any]


def role_from_agent_name(agent: str) -> str:
    """角色代理名 → 原始角色名。

    角色名以可逆编码写入代理名，这里按同一编码还原。
    """

    index = agent.rfind(_ROLE_MARKER)
    if index < 0:
        return agent
    return decode_adk_name(agent[index + len(_ROLE_MARKER) :])


def _agent_name(collaboration_id: str, role: str) -> str:
    """协作标识 + 角色名 → 角色代理名。与装配侧用同一套编码规则。"""

    from app.adk_runtime.collaboration import role_agent_name

    return role_agent_name(collaboration_id, role)


@dataclass
class _AgentState:
    """一个被派发的角色在本回合的状态。"""

    agent: str
    role: str
    task: str
    mode: str
    # 派发时刻：实时用 monotonic，重建用事件时间戳（两种时钟不混用）
    started_at: float
    finished: bool = False
    failed: bool = False
    thinking: str = ""
    text: str = ""
    tools: list[dict[str, Any]] = field(default_factory=list)
    # 收口时刻（与 started_at 同一时钟）；未收口为 None
    ended_at: float | None = None

    @property
    def elapsed_ms(self) -> int:
        """这一路跑了多久（毫秒）。还没确定收口时刻时按 0 算。"""
        end = self.ended_at
        if end is None:
            return 0
        return max(0, round((end - self.started_at) * 1000))

    def elapsed_at(self, moment: float) -> int:
        """相对某个时刻的耗时：收口帧按发出时刻算。"""

        return max(0, round((moment - self.started_at) * 1000))


@dataclass
class CollaborationProjection:
    """协作事件投影器：把协调者与子代理的事件翻译成协作帧。"""

    root_agent_name: str
    collaboration_id: str
    agents: dict[str, _AgentState] = field(default_factory=dict)
    dispatched: set[str] = field(default_factory=set)
    # 已派发过的调用 id：同一次调用不重复派发
    dispatched_calls: set[str] = field(default_factory=set)
    # 用事件时间戳计时（重建模式）：实时模式下用 monotonic 计时，
    # 两种时钟不能混算，切换模式时必须显式指定。
    use_event_time: bool = False
    # 当前处理的事件：重建模式取它的时间戳
    _current_event: Any = None

    def _now(self, event: Any = None) -> float:
        """当前时刻：重建模式取事件时间戳，实时模式取单调时钟。"""

        if self.use_event_time and event is not None:
            timestamp = getattr(event, "timestamp", None)
            if isinstance(timestamp, (int, float)):
                return float(timestamp)
        return time.monotonic()

    def register_agent(self, name: str) -> None:
        """登记已知的子代理名。"""

        self.agents.setdefault(
            name,
            _AgentState(
                agent=name,
                role=role_from_agent_name(name),
                task="",
                mode="parallel",
                started_at=self._now(),
            ),
        )

    def is_sub_agent(self, author: str | None) -> bool:
        """判断事件是否来自子代理。

        根代理名之外的 author 都是子代理：ADK 给子代理事件打的是子代理自己的
        名，不区分静态委派与动态委派。用户消息的 author 是 `user`，不是代理。
        """
        if not author or author == self.root_agent_name:
            return False
        if author == "user":
            return False
        return True

    def project_event(self, event: Any) -> list[CollaborationFrame]:
        """把一个 ADK 事件投影成协作帧列表。"""

        self._current_event = event
        author = getattr(event, "author", "") or ""
        if author == self.root_agent_name:
            return self._project_root_event(event)
        if not self.is_sub_agent(author):
            return []
        return self._project_sub_agent_event(author, event)

    # ------------------------------------------------------------------
    # 协调者事件：派发与收口
    # ------------------------------------------------------------------
    def _project_root_event(self, event: Any) -> list[CollaborationFrame]:
        frames: list[CollaborationFrame] = []
        content = getattr(event, "content", None)
        parts = content.parts if content else None
        for part in parts or []:
            call = getattr(part, "function_call", None)
            if call and getattr(call, "name", "") == DELEGATE_TOOL_NAME:
                frames.extend(self._dispatch_frames(call))
            response = getattr(part, "function_response", None)
            if response and getattr(response, "name", "") == DELEGATE_TOOL_NAME:
                frames.extend(self._settle_frames(response))
        return frames

    def _dispatch_frames(self, call: Any) -> list[CollaborationFrame]:
        """协调者派发整队：按成员声明逐个生成派发帧。"""

        args = getattr(call, "args", None)
        if not isinstance(args, dict):
            # 流式下发的工具调用可能还没有实参：等完整调用到达再派发。
            return []
        members_raw = args.get("members_json", "")
        default_task = args.get("task", "")
        if not isinstance(members_raw, str) or not isinstance(default_task, str):
            raise TypeError("delegate_task 参数类型非法")
        call_id = getattr(call, "id", "") or ""
        if call_id in self.dispatched_calls:
            # 同一次调用可能先来空实参后来完整实参：只派发一次
            return []
        try:
            members = json.loads(members_raw or "[]")
        except ValueError:
            # 声明非法时由工具报错收口，这里不重复造帧
            return []
        if not isinstance(members, list):
            return []
        self.dispatched_calls.add(call_id)
        frames: list[CollaborationFrame] = []
        for item in members:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role", "")).strip()
            if role == "":
                continue
            task = str(item.get("task", "") or default_task).strip()
            mode = str(item.get("mode", "parallel")).strip()
            agent = self._agent_name_for(role)
            self.agents[agent] = _AgentState(
                agent=agent,
                role=role,
                task=task,
                mode=mode,
                started_at=self._now(self._current_event),
            )
            self.dispatched.add(agent)
            frames.append(
                CollaborationFrame(
                    event=DISPATCH_EVENT,
                    data={
                        "agent": agent,
                        "role": role,
                        "task": task,
                        "mode": mode,
                        "call_id": call_id,
                    },
                )
            )
        logger.info(
            "协作派发 roles=%s",
            [str(item.get("role", "")) for item in members if isinstance(item, dict)],
        )
        return frames

    def _agent_name_for(self, role: str) -> str:
        """角色名 → 代理名。

        实时模式下按本次协作的标识派生；重建模式下事件里带着真实代理名，
        按角色名匹配已登记的代理，避免生成第二个名字不同的同角色条目。
        """
        for agent in self.agents:
            if role_from_agent_name(agent) == role:
                return agent
        return _agent_name(self.collaboration_id, role)

    def _settle_frames(self, response: Any) -> list[CollaborationFrame]:
        """整队收口：按工具结果把各路标记为完成或失败。"""

        payload = getattr(response, "response", None)
        failed = False
        succeeded_roles: set[str] = set()
        if isinstance(payload, dict):
            if payload.get("error"):
                failed = True
            results = payload.get("results")
            if isinstance(results, list):
                for item in results:
                    if isinstance(item, dict):
                        role = str(item.get("role", "")).strip()
                        if role != "":
                            succeeded_roles.add(role)
        frames: list[CollaborationFrame] = []
        for agent, state in self.agents.items():
            if state.finished:
                continue
            # 工具整体失败时，未出现在结果里的成员都算失败
            is_failed = failed and state.role not in succeeded_roles
            if not failed and state.role not in succeeded_roles:
                continue
            state.finished = True
            state.failed = is_failed
            # 收口时刻留给子代理自己的终态事件确定：整队收口帧可能早于
            # 子代理真正跑完（ADK 的并发执行下两者不是同一时刻）。
            state.ended_at = None
            frames.append(
                CollaborationFrame(
                    event=DONE_EVENT,
                    data={
                        "agent": agent,
                        "role": state.role,
                        "status": "failed" if is_failed else "done",
                        "elapsed_ms": state.elapsed_at(self._now(self._current_event)),
                    },
                )
            )
        return frames

    # ------------------------------------------------------------------
    # 子代理事件：正文、思考、工具
    # ------------------------------------------------------------------
    def _project_sub_agent_event(self, author: str, event: Any) -> list[CollaborationFrame]:
        state = self.agents.get(author)
        if state is None:
            self.register_agent(author)
            state = self.agents[author]
        frames: list[CollaborationFrame] = []
        content = getattr(event, "content", None)
        parts = content.parts if content else None
        for part in parts or []:
            text = getattr(part, "text", None)
            if text:
                event_name = THINKING_EVENT if getattr(part, "thought", False) else DELTA_EVENT
                if event_name == THINKING_EVENT:
                    state.thinking += text
                else:
                    state.text += text
                frames.append(
                    CollaborationFrame(
                        event=event_name,
                        data={"agent": author, "role": state.role, "text": text},
                    )
                )
            call = getattr(part, "function_call", None)
            if call:
                tool = {
                    "call_id": getattr(call, "id", "") or "",
                    "name": getattr(call, "name", "") or "",
                    "args": _call_args(call),
                    "phase": "start",
                    "result": {},
                }
                state.tools.append(tool)
                frames.append(
                    CollaborationFrame(
                        event=TOOL_EVENT,
                        data={
                            "agent": author,
                            "role": state.role,
                            "name": tool["name"],
                            "call_id": tool["call_id"],
                            "phase": "start",
                            "args": tool["args"],
                        },
                    )
                )
            response = getattr(part, "function_response", None)
            if response:
                result = dict(getattr(response, "response", None) or {})
                _merge_tool_result(state.tools, getattr(response, "id", "") or "", result)
                frames.append(
                    CollaborationFrame(
                        event=TOOL_EVENT,
                        data={
                            "agent": author,
                            "role": state.role,
                            "name": getattr(response, "name", "") or "",
                            "call_id": getattr(response, "id", "") or "",
                            "phase": "end",
                            "result": result,
                        },
                    )
                )
        # 终态事件：该路代理说完最后一句
        if _is_final_event(event):
            if not state.finished:
                state.finished = True
                state.ended_at = self._now(event)
                frames.append(
                    CollaborationFrame(
                        event=DONE_EVENT,
                        data={
                            "agent": author,
                            "role": state.role,
                            "status": "done",
                            "elapsed_ms": state.elapsed_ms,
                        },
                    )
                )
            elif state.ended_at is None:
                # 整队收口帧先到、子代理终态后到：以子代理自己的终态时刻为准，
                # 否则耗时会算成「派发到收口通知」的间隔，而不是它真正跑了多久。
                state.ended_at = self._now(event)
        return frames


def _merge_tool_result(tools: list[dict[str, Any]], call_id: str, result: dict[str, Any]) -> None:
    """工具结果并回对应的调用项：同 call_id 合并成一条。"""

    for tool in tools:
        if tool["call_id"] == call_id:
            tool["phase"] = "end"
            tool["result"] = result
            return


def _is_final_event(event: Any) -> bool:
    """判断 ADK 事件是否为该代理的终态事件。"""

    is_final = getattr(event, "is_final_response", None)
    if callable(is_final):
        try:
            return bool(is_final())
        except Exception:  # noqa: BLE001 - 终态判定失败不应打断帧流
            return False
    return False


def _call_args(call: Any) -> dict[str, Any]:
    """工具调用实参：非字典时按空实参处理。"""

    args = getattr(call, "args", None)
    if isinstance(args, dict):
        return args
    return {}


def dispatch_frame(agent: str, role: str, task: str, *, call_id: str = "") -> CollaborationFrame:
    """构造派发帧：协调者把任务派给某个子代理。"""
    return CollaborationFrame(
        event=DISPATCH_EVENT,
        data={"agent": agent, "role": role, "task": task, "call_id": call_id},
    )


def done_frame(agent: str) -> CollaborationFrame:
    """构造子代理完成帧。"""
    return CollaborationFrame(
        event=DONE_EVENT,
        data={"agent": agent},
    )
