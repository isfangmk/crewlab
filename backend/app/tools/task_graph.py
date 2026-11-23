"""任务图工具：主代理一次下发完整 DAG，用户确认后按拓扑执行。

submit_task_graph 建草稿（draft 态），get_task_graph 取进度快照，
update_task_graph 在草稿态调整整图。节点用局部 id 与 depends_on 表达依赖：
空依赖并行起跑，多依赖汇合，形成并行/串行/混合统一拓扑。
"""

from __future__ import annotations

import logging
from typing import Any

from app.adk_runtime.headless import WorkerBudget
from app.db import SessionLocal
from app.schemas.task_graph import (
    TaskGraphChangeProposal,
    TaskGraphNodeSpec,
    TaskGraphSpec,
    apply_changes,
)

logger = logging.getLogger(__name__)


def _parse_spec(nodes_json: str, edges_json: str, title: str, question: str) -> TaskGraphSpec:
    """解析并校验图定义 JSON；抛 ValueError 由工具转成 error 结果。"""

    import json

    raw_nodes = json.loads(nodes_json)
    if not isinstance(raw_nodes, list):
        raise ValueError("nodes_json 必须是数组")
    nodes = [TaskGraphNodeSpec.model_validate(item) for item in raw_nodes]
    raw_edges = json.loads(edges_json or "[]")
    from app.schemas.task_graph import TaskGraphEdgeSpec

    edges = [TaskGraphEdgeSpec.model_validate(item) for item in raw_edges]
    return TaskGraphSpec(
        title=title,
        question=question,
        nodes=nodes,
        edges=edges,
    )


async def submit_task_graph(
    title: str,
    question: str,
    nodes_json: str,
    edges_json: str = "[]",
    max_steps_per_node: int = 12,
    timeout_seconds_per_node: int = 300,
    token_budget_per_node: int = 150000,
    tool_context: Any = None,
) -> dict:
    """提交一张任务图草稿，用户确认后按依赖拓扑执行，收尾自动汇总进对话。

    title: 图标题（短，概括任务）。
    question: 总目标：用户要解决的问题，随上下文传给每个节点。
    nodes_json: 节点 JSON 数组，每项 {"id","name","target","instruction","tools","skills","agent_id","depends_on"}：
      - id 是局部标识（字母开头的英文，如 a/b/extract），仅供 depends_on 引用，不展示给用户；
      - name 是展示名，必须是具体任务动作（如「查询最近24小时告警」「统计各级别日志条数」），
        禁止用 A/B/C、"并行节点"、"节点1" 这类 id 或拓扑角色名——用户看到的是 name，要能一眼看出这步干什么；
      - target 是本节点要排查/执行的具体对象（精确到服务/实例/指标名，不要写"系统""全局"这类泛称）；
      - instruction 是本节点的明确排查边界，必须写清：具体查哪个对象的哪些数据、时间窗、
        用什么口径判定、拿到哪些证据即可收尾；禁止写"全面排查""结合XX定位瓶颈"这类无边界措辞，
        禁止让节点自行扩大范围去遍历所有服务/指标——范围越窄越好，够回答本节点问题即止；
      - tools 是本节点要调用的工具名数组。指定 agent_id 时留空 [] 即用该助理自带的工具白名单执行
        （助理最清楚自己该用哪个工具，默认走这条路）；只有需要把助理能力收窄到某几个工具时才显式声明，
        此时必须写可见工具清单里的完整名称：MCP 工具写 mcp__<server>__<tool> 全名
        （如 mcp__obs-tools__search_logs），裸名不挂载、禁止使用，工具须在该助理的工具边界内、不要编造。
        无论何种情况都禁止填 mcp__<server>__search_tools / load_tool 这类工具检索内务工具——它们是运行时
        临时找工具用的，写进来会让节点退化成 search→load；子节点只做取证不产图，也禁止填 run_python
        （图表统一由收尾汇总产出）；不要写占位值。
      - skills 是本节点要装配的技能 key 数组。指定 agent_id 时留空 [] 即继承该助理自带技能；
        只有要覆盖助理默认技能时才显式写 key（必须是可用技能清单里的完整名称、不要编造），
        显式写空数组则本节点不装配任何技能。
      - agent_id 是可选的本节点复用助理标识（如 diagnosis-logs）：指定后本节点复用该助理的
        人设/工具白名单/技能/知识范围，tools/skills 留空即沿用这些自带能力，非空则按声明收窄或覆盖；
        留空 agent_id 用通用节点人设。跨领域排查时给每个领域节点指定对应专项助理；
      - depends_on 是前驱 id 数组：留空=与其它起点并行，多个=等全部前驱完成的汇合点。
      1..16 个节点。
    edges_json: 额外依赖边 JSON 数组 [{"source","target"}]，与 depends_on 合并；一般留空。
    max_steps_per_node: 每节点最大模型调用次数。
    timeout_seconds_per_node: 每节点墙钟超时秒数。
    token_budget_per_node: 每节点 token 软限，超限中止该节点。

    创建后图处于待确认草稿态，用户在任务图卡确认后执行；过程中各节点状态实时更新，
    全部收口后写一条带证据与图表的汇总进对话流。
    """

    from app.models.chat import ChatSession
    from app.services.taskgraph import task_graph_service

    session = getattr(tool_context, "session", None) if tool_context is not None else None
    session_id = getattr(session, "id", "") or ""
    if not session_id:
        return {"error": "缺少会话上下文，无法提交任务图"}
    if not title.strip():
        return {"error": "title 不能为空"}
    if not question.strip():
        return {"error": "question 不能为空"}
    try:
        spec = _parse_spec(nodes_json, edges_json, title.strip(), question.strip())
    except Exception as exc:  # noqa: BLE001 - JSON/pydantic 校验错误统一转 error 结果
        return {"error": f"任务图定义不合法: {exc}"}

    budget = WorkerBudget(
        max_steps=max(1, int(max_steps_per_node)),
        timeout_seconds=max(1, int(timeout_seconds_per_node)),
        token_budget=max(0, int(token_budget_per_node)),
    )
    async with SessionLocal() as db:
        session_row = await db.get(ChatSession, session_id)
        created_by = session_row.owner_user_id if session_row is not None else None
        graph = await task_graph_service.submit_graph(
            db,
            session_id=session_id,
            spec=spec,
            budget=budget,
            created_by=created_by,
        )
        graph_uid = graph.graph_uid

    logger.info(
        "submit_task_graph 创建任务图 graph_uid=%s title=%s nodes=%s",
        graph_uid,
        title,
        len(spec.nodes),
    )
    async with SessionLocal() as db:
        result = await task_graph_service.tool_result_wire(db, graph_uid)
    result["message"] = (
        "任务图已创建并等待用户确认；用户确认后按依赖拓扑执行，全部收口后自动汇总。"
    )
    return result


async def get_task_graph(graph_uid: str) -> dict:
    """按图标识取执行进度快照：各节点状态、结论、证据与用量。

    graph_uid: 任务图标识（submit_task_graph 返回或任务图卡参数里）。
    """

    if not graph_uid.strip():
        return {"error": "graph_uid 不能为空"}
    from app.services.taskgraph import task_graph_service

    async with SessionLocal() as db:
        wire = await task_graph_service.get_graph_wire(db, graph_uid.strip())
    if wire is None:
        return {"error": f"任务图不存在: {graph_uid}"}
    return wire


async def update_task_graph(
    graph_uid: str, nodes_json: str, edges_json: str = "[]"
) -> dict:
    """按用户意见调整任务图节点与依赖（整图替换）；仅草稿态可改。

    graph_uid: 任务图标识。
    nodes_json: 新的节点 JSON 数组，格式同 submit_task_graph。
    edges_json: 额外依赖边，格式同 submit_task_graph。
    """

    if not graph_uid.strip():
        return {"error": "graph_uid 不能为空"}
    from app.services.taskgraph import task_graph_service

    try:
        async with SessionLocal() as db:
            graph = await task_graph_service.get_graph_row(db, graph_uid.strip())
            if graph is None:
                return {"error": f"任务图不存在: {graph_uid}"}
            spec = _parse_spec(nodes_json, edges_json, graph.title, graph.question)
            ok = await task_graph_service.update_spec(db, graph_uid.strip(), spec)
            if not ok:
                return {"error": "任务图不存在或已开始执行，无法调整"}
            return await task_graph_service.tool_result_wire(db, graph_uid.strip())
    except Exception as exc:  # noqa: BLE001 - JSON/pydantic 校验错误统一转 error 结果
        return {"error": f"任务图定义不合法: {exc}"}


async def propose_task_graph_change(
    changes_json: str,
    graph_uid: str = "",
    title: str = "",
    tool_context: Any = None,
) -> dict:
    """对草稿任务图提交一组增量变更（新增/修改/删除节点、增删依赖）。

    与 update_task_graph 的整图替换不同，这里只需描述「改什么」，不必重发整张图：
    changes_json 是变更数组，每项 {"op": ...}：
      - {"op":"add_node","node":{...}}          新增节点，node 格式同 submit_task_graph
      - {"op":"update_node","id":"A","name":...} 改节点字段，只填要改的字段
      - {"op":"remove_node","id":"A"}          删除节点及其相关依赖
      - {"op":"add_edge","source":"A","target":"B"}   增加 A→B 依赖
      - {"op":"remove_edge","source":"A","target":"B"} 移除 A→B 依赖
    可带 title 更新图标题。graph_uid 留空则自动定位当前会话最新草稿图。
    该工具会先展示变更给用户确认，确认后才写入草稿；仅草稿态可改。
    """
    import json

    from app.models.chat import ChatSession
    from app.services.taskgraph import task_graph_service

    session = getattr(tool_context, "session", None) if tool_context is not None else None
    session_id = getattr(session, "id", "") or ""

    try:
        raw = json.loads(changes_json)
        # changes_json 对外约定是变更数组；pydantic 提案模型要求对象，这里统一包一层。
        if not isinstance(raw, list):
            raise ValueError("changes_json 必须是变更数组")
        proposal = TaskGraphChangeProposal.model_validate({"changes": raw})
    except Exception as exc:  # noqa: BLE001 - JSON/pydantic 校验错误统一转 error 结果
        return {"error": f"任务图变更不合法: {exc}"}

    try:
        async with SessionLocal() as db:
            # 定位目标图：显式 uid 优先，否则取本会话最新草稿图，免去用户报 uid。
            target_uid = graph_uid.strip()
            if not target_uid:
                if not session_id:
                    return {"error": "缺少会话上下文，无法定位任务图"}
                drafts, _ = await task_graph_service.list_graphs(
                    db, session_id=session_id, limit=20
                )
                draft = next(
                    (g for g in drafts if g.get("status") == "draft"), None
                )
                if draft is None:
                    return {"error": "当前会话没有可修改的草稿任务图"}
                target_uid = str(draft.get("graph_uid") or "")
            if not target_uid:
                return {"error": "无法定位任务图"}

            graph = await task_graph_service.get_graph_row(db, target_uid)
            if graph is None:
                return {"error": f"任务图不存在: {target_uid}"}
            if graph.status != "draft":
                return {"error": "任务图已开始执行，无法调整"}

            current = TaskGraphSpec.model_validate_json(graph.spec_json or "{}")
            next_spec = apply_changes(current, proposal)

            if title.strip():
                next_spec.title = title.strip()[:256]
            ok = await task_graph_service.update_spec(db, target_uid, next_spec)
            if not ok:
                return {"error": "任务图不存在或已开始执行，无法调整"}

            # 审计与通知：工具路径也要留痕；通知在 update_spec 内统一发出，
            # 覆盖对话改图与卡片手工改图两条路径。
            from app.services.observability.audit_service import write_audit

            session_row = await db.get(ChatSession, session_id) if session_id else None
            await write_audit(
                actor_user_id=session_row.owner_user_id if session_row else (graph.created_by or 0),
                action="task_graph.edit",
                resource_type="task_graph_run",
                resource_id=target_uid,
                detail={"source": "chat_tool", "changes": proposal.model_dump(mode="json")},
            )
            result = await task_graph_service.tool_result_wire(db, target_uid)
            result["message"] = "任务图草稿已按你的意见更新，确认后即可执行。"
            return result
    except Exception as exc:  # noqa: BLE001 - 变更应用/落库错误统一回灌模型自查
        return {"error": f"任务图变更失败: {exc}"}
