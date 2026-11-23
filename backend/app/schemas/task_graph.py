"""统一任务图定义：主代理一次下发节点与依赖，编排器据此展开成 DAG 执行。

一张图里 depends_on 表达全部拓扑语义：
  - 空依赖 = 起点，与其余起点并行起跑；
  - 单依赖 = 串行后继；
  - 多依赖 = 汇合，等全部前驱完成后才起跑。

节点用 spec 内的局部 id 互相引用（如 A / B / C），落库时另分配 node_uid
作事件路由标识。显式 edges 作为 depends_on 的补充，便于表达更复杂的连线。
"""

from __future__ import annotations

import re
from typing import Annotated, Literal, Union

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.workflow import NODE_ID_PATTERN

# 节点局部 id 与编排器 WorkflowNode 共用同一正则（见 workflow.NODE_ID_PATTERN）：
# 两处口径必须一致，否则「草稿能建、执行时才炸」。
# 节点指定助理的标识：与 UserAgent 命名规则同款（小写字母开头的标识）。
_AGENT_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")

# 编排器保留 id：任务节点不能用，否则与 start/end/join 冲突。
_RESERVED_NODE_IDS = {"start", "end", "join", "__start__", "__START__"}

# 工具名哨兵：显式声明「不挂任何工具」，区别于未声明的全量。
NO_TOOLS_SENTINEL = "__none__"

_MAX_NODES = 16
_MAX_TOOLS_PER_NODE = 8


class TaskGraphNodeSpec(BaseModel):
    """一个任务节点：局部 id 供依赖引用，node_uid 在落库时生成。"""

    id: str = Field(min_length=1, max_length=64, description="节点局部 id，供依赖引用，须字母开头且最长 64，不能用编排器保留名")
    name: str = Field(default="", max_length=128, description="节点展示名称，最长 128；留空时用默认名")
    target: str = Field(min_length=1, max_length=2000, description="节点目标，描述本节点要处理的对象或任务目标，最长 2000")
    instruction: str = Field(default="", max_length=8000, description="节点执行指令，告诉该节点具体做什么，最长 8000；留空用默认指令")
    tools: list[str] = Field(default_factory=list, description="本节点工具名列表，最多 8 个；指定 agent_id 时留空 = 用该助理自带工具白名单（默认），非空则按声明收窄；禁填 search_tools/load_tool 检索内务工具与子节点的 run_python")
    skills: list[str] = Field(default_factory=list, description="本节点技能 key 列表，最多 8 个；指定 agent_id 时留空 = 继承该助理自带技能，显式列出才覆盖")
    agent_id: str = Field(default="", max_length=64, description="可选：指定本节点复用该助理的人设/工具/知识范围；留空用通用节点人设")
    depends_on: list[str] = Field(default_factory=list, description="依赖的前驱节点局部 id 列表；空表示起点并行执行，多依赖需全部完成才启动")

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        node_id = value.strip()
        if NODE_ID_PATTERN.fullmatch(node_id) is None:
            raise ValueError(f"节点 id 不合法: {value!r}（只能字母/下划线开头，字母/数字/下划线，最长 64）")
        if node_id.lower() in {item.lower() for item in _RESERVED_NODE_IDS}:
            raise ValueError(f"节点 id 是编排器保留字: {node_id}")
        return node_id

    @field_validator("agent_id")
    @classmethod
    def _validate_agent_id(cls, value: str) -> str:
        agent_id = str(value).strip()
        if agent_id == "":
            return ""
        if not _AGENT_ID_RE.fullmatch(agent_id):
            raise ValueError(f"agent_id 不合法: {value!r}")
        if agent_id in ("default", "platform-assistant"):
            raise ValueError(f"agent_id 不能为内置助理: {agent_id}")
        return agent_id

    @field_validator("tools")
    @classmethod
    def _validate_tools(cls, value: list[str]) -> list[str]:
        tools = [str(item).strip() for item in value if str(item).strip()]
        if len(tools) > _MAX_TOOLS_PER_NODE:
            raise ValueError(f"单节点工具数不能超过 {_MAX_TOOLS_PER_NODE}")
        return tools

    @field_validator("skills")
    @classmethod
    def _validate_skills(cls, value: list[str]) -> list[str]:
        skills = [str(item).strip() for item in value if str(item).strip()]
        if len(skills) > _MAX_TOOLS_PER_NODE:
            raise ValueError(f"单节点技能数不能超过 {_MAX_TOOLS_PER_NODE}")
        return skills

    @field_validator("depends_on")
    @classmethod
    def _validate_depends_on(cls, value: list[str]) -> list[str]:
        deps: list[str] = []
        for item in value:
            dep = str(item).strip()
            if dep and dep not in deps and dep != NO_TOOLS_SENTINEL:
                deps.append(dep)
        return deps


class TaskGraphEdgeSpec(BaseModel):
    """显式依赖边：source 完成后 target 才可执行；与 depends_on 合并去重。"""

    source: str = Field(min_length=1, max_length=64, description="依赖边起点节点 id；该节点完成后 target 才可执行")
    target: str = Field(min_length=1, max_length=64, description="依赖边终点节点 id；须等待 source 完成")


class TaskGraphSpec(BaseModel):
    """完整任务图：节点集合 + 依赖关系。校验通过后才能提交执行。"""

    title: str = Field(default="", max_length=256, description="任务图标题，最长 256；留空用默认标题")
    question: str = Field(default="", max_length=8000, description="本次任务图要解答的问题或总目标，最长 8000；留空用默认")
    nodes: list[TaskGraphNodeSpec] = Field(..., min_length=1, max_length=_MAX_NODES, description=f"任务节点列表，至少 1 个、最多 {_MAX_NODES} 个")
    edges: list[TaskGraphEdgeSpec] = Field(default_factory=list, description="显式依赖边列表，与节点的 depends_on 合并去重")

    @field_validator("nodes")
    @classmethod
    def _validate_nodes(cls, value: list[TaskGraphNodeSpec]) -> list[TaskGraphNodeSpec]:
        ids = [node.id for node in value]
        if len(ids) != len(set(ids)):
            raise ValueError("节点 id 不能重复")
        return value

    @model_validator(mode="after")
    def _normalize_and_validate(self) -> TaskGraphSpec:
        by_id = {node.id: node for node in self.nodes}

        # 显式 edges 合并进 depends_on，统一成一份依赖视图。
        for edge in self.edges:
            source, target = edge.source.strip(), edge.target.strip()
            if target not in by_id or source not in by_id:
                raise ValueError(f"依赖边引用了不存在的节点: {source} -> {target}")
            if source == target:
                raise ValueError(f"节点不能依赖自身: {source}")
            if source not in by_id[target].depends_on:
                by_id[target].depends_on.append(source)

        for node in self.nodes:
            for dep in node.depends_on:
                if dep not in by_id:
                    raise ValueError(f"节点 {node.id} 依赖了不存在的节点: {dep}")

        # 无环校验：本图的边都是无条件的，成环会被底层 DAG 引擎直接拒绝。
        # 拓扑排序走不完即说明有环。
        indegree = {node.id: len(node.depends_on) for node in self.nodes}
        consumers: dict[str, list[str]] = {node.id: [] for node in self.nodes}
        for node in self.nodes:
            for dep in node.depends_on:
                consumers[dep].append(node.id)
        queue = [node_id for node_id, degree in indegree.items() if degree == 0]
        visited = 0
        while queue:
            current = queue.pop()
            visited += 1
            for consumer in consumers[current]:
                indegree[consumer] -= 1
                if indegree[consumer] == 0:
                    queue.append(consumer)
        if visited != len(self.nodes):
            raise ValueError("任务图存在环，无法执行")
        return self

    def dependencies_of(self, node_id: str) -> tuple[str, ...]:
        """取节点的全部前驱（已合并显式边），稳定顺序。"""

        for node in self.nodes:
            if node.id == node_id:
                return tuple(node.depends_on)
        return ()

    def terminal_node_ids(self) -> tuple[str, ...]:
        """取没有后继的节点（图终点），按声明顺序。"""

        depended: set[str] = set()
        for node in self.nodes:
            depended.update(node.depends_on)
        return tuple(node.id for node in self.nodes if node.id not in depended)


# ---- 对话式改图：变更提案 ----------------------------------------------------
# 模型自然语言理解后产出结构化变更，先经审批卡预览、用户确认后才 apply。
# 与整图替换不同，这里都是「增量指令」，由 apply_changes 落到当前 spec 上，
# 再复用 TaskGraphSpec 的 model_validator 做去重/依赖存在/无环校验。


class _NodeRef(BaseModel):
    """按局部 id 定位一个已有节点。"""

    id: str = Field(min_length=1, max_length=64, description="要操作的节点 id")


class _AddNode(BaseModel):
    op: Literal["add_node"] = "add_node"
    node: TaskGraphNodeSpec = Field(description="新增的完整节点定义")


class _UpdateNode(BaseModel):
    """对已有节点做字段补丁：只传要改的字段，其余保持不变。"""

    op: Literal["update_node"] = "update_node"
    id: str = Field(min_length=1, max_length=64, description="要修改的节点 id")
    name: str | None = Field(default=None, max_length=128, description="新的展示名称；不传保持不变")
    target: str | None = Field(default=None, max_length=2000, description="新的任务目标；不传保持不变")
    instruction: str | None = Field(default=None, max_length=8000, description="新的执行指令；不传保持不变")
    tools: list[str] | None = Field(default=None, description="新的工具白名单；不传保持不变")
    skills: list[str] | None = Field(default=None, description="新的技能列表；不传保持不变")
    agent_id: str | None = Field(default=None, description="新的助理标识；不传保持不变")
    depends_on: list[str] | None = Field(default=None, description="新的依赖列表；不传保持不变")


class _RemoveNode(BaseModel):
    op: Literal["remove_node"] = "remove_node"
    id: str = Field(min_length=1, max_length=64, description="要删除的节点 id")


class _AddEdge(BaseModel):
    op: Literal["add_edge"] = "add_edge"
    source: str = Field(min_length=1, max_length=64, description="前驱节点 id")
    target: str = Field(min_length=1, max_length=64, description="后继节点 id")


class _RemoveEdge(BaseModel):
    op: Literal["remove_edge"] = "remove_edge"
    source: str = Field(min_length=1, max_length=64, description="前驱节点 id")
    target: str = Field(min_length=1, max_length=64, description="后继节点 id")


TaskGraphChange = Annotated[
    Union[_AddNode, _UpdateNode, _RemoveNode, _AddEdge, _RemoveEdge],
    Field(discriminator="op"),
]


class TaskGraphChangeProposal(BaseModel):
    """一组对草稿图的增量变更；先预览后落库。"""

    changes: list[TaskGraphChange] = Field(..., min_length=1, description="变更列表，至少一项")
    title: str | None = Field(default=None, max_length=256, description="可选：仅当提供时更新图标题")


def apply_changes(spec: TaskGraphSpec, proposal: TaskGraphChangeProposal) -> TaskGraphSpec:
    """把增量变更应用到当前 spec，返回新 spec。

    校验分两层：变更本身的可行性（节点存在、id 不冲突）在这里即时报错；
    结构合法性（无环、依赖存在）交给 TaskGraphSpec 构造时的 model_validator，
    与 submit_task_graph 共用同一收口，不另写一套校验。
    """
    nodes: dict[str, TaskGraphNodeSpec] = {node.id: node.model_copy(deep=True) for node in spec.nodes}
    edges: list[TaskGraphEdgeSpec] = [edge.model_copy(deep=True) for edge in spec.edges]

    for change in proposal.changes:
        if isinstance(change, _AddNode):
            if change.node.id in nodes:
                raise ValueError(f"新增节点 id 已存在: {change.node.id}")
            nodes[change.node.id] = change.node.model_copy(deep=True)
        elif isinstance(change, _UpdateNode):
            node = nodes.get(change.id)
            if node is None:
                raise ValueError(f"要修改的节点不存在: {change.id}")
            patch = change.model_dump(exclude={"op", "id"}, exclude_unset=True)
            for key, value in patch.items():
                # 显式传 null 视为「不改」，避免把必填字段置空触发约束错误。
                if value is not None:
                    setattr(node, key, value)
        elif isinstance(change, _RemoveNode):
            if change.id not in nodes:
                raise ValueError(f"要删除的节点不存在: {change.id}")
            nodes.pop(change.id)
            # 同时移除指向该节点的边与其他节点对该节点的依赖，避免悬空引用。
            edges = [e for e in edges if e.source != change.id and e.target != change.id]
            for remain in nodes.values():
                remain.depends_on = [d for d in remain.depends_on if d != change.id]
        elif isinstance(change, _AddEdge):
            if change.source not in nodes or change.target not in nodes:
                raise ValueError(f"新增依赖边引用了不存在的节点: {change.source} -> {change.target}")
            edges.append(TaskGraphEdgeSpec(source=change.source, target=change.target))
        elif isinstance(change, _RemoveEdge):
            edges = [
                e for e in edges
                if not (e.source == change.source and e.target == change.target)
            ]
            target = nodes.get(change.target)
            if target is not None and change.source in target.depends_on:
                target.depends_on = [d for d in target.depends_on if d != change.source]

    if not nodes:
        raise ValueError("变更后的任务图没有节点")
    return TaskGraphSpec(
        title=proposal.title if proposal.title is not None else spec.title,
        question=spec.question,
        nodes=list(nodes.values()),
        edges=edges,
    )
