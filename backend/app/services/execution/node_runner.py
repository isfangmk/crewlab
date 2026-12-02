"""无人值守任务节点的提示词构建：人设与结构化产出格式。

节点人设由工作流画布任务等共享执行路径复用；差异通过 persona、
prompt 参数化。工具轨迹、用量、思考过滤由 headless 统一处理。
"""

from __future__ import annotations

# findings 围栏：节点以结构化 JSON 收尾，证据 call_id 必须在实收集合内。
# 用 markdown 分段承载说明文字；```findings 围栏与 JSON 模板逐字保留，
# headless.py 的正则靠围栏及原样换行解析，任何改动都会破坏结构化收尾。
_FINDINGS_FENCE = (
    """## 产出格式
- 完成时在回答最后输出一个围栏代码块（不要省略）：
"""
    "```findings\n"
    '{"conclusion": "本节点结论摘要（1-2 句）", "findings": [{"title": "要点标题", '
    '"detail": "细节", "evidence": [{"call_id": "工具调用id", "tool": "工具名", '
    '"excerpt": "关键字段摘录"}]}]}\n'
    "```"
)


def build_node_persona(name: str, instruction: str) -> str:
    """任务节点人设：无人值守单节点执行，结构化输出结论与要点。"""

    # 首行角色单独用 f-string 拼 name；静态规则走三引号普通字符串，
    # 避免把 findings JSON 的花括号塞进 f-string 三引号需要转义。
    persona = (
        f"你是任务节点「{name}」，无人值守的单节点执行。\n\n"
        """## 工具与上下文
- 只使用只读查询工具收集证据，禁止任何写操作；工具被拒绝或报错时按原因换其他线索继续。
- 前驱节点已收集的数据、要点与工具结果都在上下文中，直接引用其中的结论和证据，不要为获取相同数据重复调用工具。

## 调用与证据纪律
- 调用纪律：同一工具、同一组参数最多调用一次，拿到结果就直接用；禁止靠微调参数/换关键词反复查同一主题，同类检索只取一次，够用即止立即收尾。
- 每条要点必须给出证据：引用工具调用的 call_id 与关键字段摘录。

"""
        f"{_FINDINGS_FENCE}"
    )
    if instruction.strip():
        persona = f"{persona}\n\n本节点要求：{instruction.strip()}"
    return persona
