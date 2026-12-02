# Agent 装配架构

平台用 ADK（Google Agent Development Kit）的 `LlmAgent` 装配智能体，**禁止自研 agent loop**：产品侧只负责「按配置组装 + 回调闸门 + 事件桥接 + 持久化」，推理循环、工具调度、暂停恢复全部交给 ADK。装配层是全局收口——所有能力（工具、技能、MCP、审批、错误兜底）都在这里汇合。

## 三个装配工厂（adk_runtime/agent_factory.py）

| 工厂 | 用途 | 关键装配 |
|---|---|---|
| `build_chat_agent` | 对话主路径、playground、审批续跑 | 模型 + 人设 + 工具 + 技能 + before_tool_callback；错误兜底由 App 插件统一挂载 |
| `build_workflow_agent` | 工作流节点内的模型调用 | 同上但带 `WORKFLOW_LLM_TIMEOUT_SECONDS=180` 兜底 |
| `build_switch_agent` | 路由/切换用途的轻量 Agent | 精简装配 |

```mermaid
flowchart TD
  PROV["provider 配置 llm_providers<br/>base_url·api_key·模型名"] --> CM["compose_litellm_model → LiteLlm"]
  EXTRA["thinking 开关"] --> T["apply_thinking_extra<br/>thinking(DashScope) + reasoning_effort(OpenAI) 双形态并注入"]
  T --> CM
  AGENTCFG["助理配置<br/>persona_instruction"] --> CP["compose_persona(db, agent)<br/>人设 + 当前时间（每回合现算）"]
  BUNDLE["agent_tool_service.build_agent_tool_bundle<br/>工具/确认名单/禁用名单/规则动作"] --> TOOLS["内置工具 + 知识工具 + MCP toolset + SkillToolset"]
  CM --> AGENT["LlmAgent"]
  CP --> AGENT
  TOOLS --> AGENT
  CB["before_tool_callback<br/>tool_approval 闸门"] --> AGENT
  PLUGIN["App 插件 ToolErrorPlugin<br/>统一错误兜底/计费/耗时/截断"] --> RUN
  AGENT --> RUN["ADK InMemoryRunner"]
```

**要点**：

- `build_chat_agent` 签名仅支持外部注入 `before_tool_callback`；未注入时默认挂 `build_before_tool_callback(...)`。
- `SkillToolset` 用 EAGER discovery：目录（名称+描述）随会话装配可见，正文仍由 `load_skill` 按需加载（见《Skill架构》）。
- `apply_thinking_extra` 两种形态并注入——`thinking`（DashScope）与 `reasoning_effort`（OpenAI），「网关认哪种由它自己定」；custom provider 未声明时也强制注入。不强加 `openai/` 前缀或某家专属字段。
- `max_turns` 装配期校验（0 不限），实际限轮由 Runner 的 `RunConfig.max_llm_calls` 生效。

## 能力面装配八步（agent_service / agent_tool_service）

`build_agent_tool_bundle` 是一次装配的单一收口，按固定顺序合成最终能力面：

1. **技能解析**：`resolve_skills(db, agent.skills)` 得到运行时技能集合。
2. **工具白名单**：`effective_allowed_tools(agent)`；MCP server 按白名单过滤（内置工具常驻装配、不走白名单）。
3. **MCP 工具装配**：预热向量缓存后，二选一——
   - 无人值守节点已知要用哪些工具：`direct_mcp_tools=True` 时按名直接挂实体，跳过 search→load；
   - 对话路径：挂 `SearchableToolset`，白名单决定检索目录，命中的仍需 `search/load`。
4. **确认名单**：MCP 工具默认免审（无 server 策略）；只有助理只读模式下把该助理用到的全部 MCP 工具拉进确认名单。
5. **禁用名单**：`agent_disallowed_tool_names`。
6. **非 safe 内置工具默认进闸**：如 `delete_memory`（risk=mutating）默认进确认名单，内置工具按自身 risk 决定审批、不受审批规则控制。
7. **审批规则动作**：`resolve_actions` 只匹配 MCP 工具 → `rule_actions` → `apply_rule_actions` 改写确认/禁用名单（首条命中；未命中规则的 MCP 工具免审）。
8. **产出 bundle**：`allowed_tools / confirm_tool_names / disallowed_tool_names / rule_actions / runtime_skills` 交给 agent_factory 装配。

## 提示词三块来源

1. **CHAT_AGENT_INSTRUCTION**（全局纪律）：多工具节奏（说明→调用→结果说明→下一说明，禁止连发后补写）、澄清规则（缺必填实参/需选择时调 ask_user，禁止占位符先调用；一句话能问清才允许纯文本提问且 function call 数为 0）、图表规则（一律 `run_python` 的 chart 产出物，正文禁写 ECharts 配置或 JSON）。
2. **compose_persona**：`agent_service.compose_persona(db, agent)` 拼助理人设 + `## 当前时间`（本地时间 + 时区标签 + 星期，每回合现算）。这是 chat / 审批恢复 / playground 三路汇合点。
3. **工具返回值**：检索结果、代码输出等走工具通道，不人工拼进提示词。

长期记忆通过 `compose_memory_hint` 注入（见《记忆与工具索引架构》），同样属于第 2 块的一部分。

## 横切关注点：App 级插件统一收口（run_plugins.py）

**根因**：工具异常兜底、用量计费、耗时、工具结果截断过去散落在 agent 回调和两个手写事件循环里，覆盖不全且口径易漂移；逐个包工具函数会随工具增多而遗漏。

**根因修复**：统一挂到 ADK `App(plugins=[...])`，由 `adk_runtime/run_plugins.py` 的 `ToolErrorPlugin` / `UsageTimingPlugin` / `ToolResultBudgetPlugin` 收口，所有经 `build_runner_with_plugins` 构造的 Runner（对话 / 审批续跑 / headless / 工作流）自动具备同一套行为：

- `ToolErrorPlugin.on_tool_error_callback`：异常转成带原因的错误结果回给模型——可重试、不打断本轮。日志 `工具执行失败 name=... err=...` 可追溯。
- `UsageTimingPlugin.on_event_callback`：累加 token、首字时延、工具耗时、回合耗时到进程内 `RunMetrics`（不写 session.state）。
- `ToolResultBudgetPlugin.after_tool_callback`：先去重 MCP 信封再逐字符串截断，复用 `tool_result_budget` 单一实现。

回调只观察事件时必须返回 `None`——返回非 `None` 会短路后续插件与 agent 回调。

同理，无人值守的工作流节点（`services/execution/node_runner.py`）因运行在无事件循环的 ADK 线程池，也经统一 builder 复用这套插件，不另起一套。

## 无人值守装配（services/execution/）

工作流任务节点的人设模板在 `services/execution/node_runner.py`（`build_node_persona`），真正的装配在 `services/workflow/task_executor.py:run_canvas_task`（build_chat_agent + 只读工具 + build_readonly_tool_gate），MCP 走 `services/mcp`。集中处理：会话/模型解析、工具包、知识范围、web 搜索、只读闸门、人设与工具聚焦。

- **只读闸门**：`tool_policy.py` 的 `build_readonly_tool_gate` + `filter_tools_by_focus` + `normalize_tool_focus` + `ToolFocus`；按节点声明的工具聚焦（如 `ANALYST_TOOL_NAMES` / `READONLY_TOOL_NAMES`）过滤，再挂只读回调——无人值守节点绝不能触发写工具。
- **工具聚焦引导** `FOCUS_GUIDANCE` 注入指令，约束节点只用聚焦工具。
- 装配入口记录会话/模型/工具数日志，便于排查与发现冗余调用。
- 消费者是工作流画布的 `task` / `agent` 节点（见《工作流架构》）。

## 与审批/知识/工具的边界

- 审批闸门在 `before_tool_callback` 判定（详见《工具执行权限与审批规则》与《审批与澄清交互》），装配层负责挂接，不重复实现判定逻辑。
- 知识范围 `KnowledgeScope` 与 web 搜索开关在装配时注入，检索实现在 `services/knowledge`（详见《知识库与检索架构》）。
- 工具的目录、风险、实现在 `app/tools`（详见《内置工具与技能说明》）。

## 维护地图（改代码时同步更新）

| 变更 | 改哪里 |
|---|---|
| 工厂装配 | `adk_runtime/agent_factory.py` |
| App 级插件（错误/计费/耗时/截断） | `adk_runtime/run_plugins.py`、`tool_result_budget.py`、`usage.py` |
| 能力面八步 | `services/agent/agent_tool_service.py`、`agent_service.py` |
| 子会话协作 | `tools/delegate.py`、`models/collaboration.py`，见《任务列表与多智能体协作架构》 |
| 无人值守闸门 | `services/execution/node_runner.py`、`services/execution/tool_policy.py` |
| 思考形态 | `apply_thinking_extra` + provider 配置 |
