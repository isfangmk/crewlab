/**
 * 对话改图审批卡的可读 diff 投影。
 *
 * 后端 propose_task_graph_change 的实参里 changes_json 是 JSON 字符串，
 * 直接展示原文比手填还难读。这里把它转成人类可读的增删清单：
 *   - 纯函数、不依赖组件，便于单测；
 *   - 只做展示投影，不参与落库（落库仍由后端 TaskGraphSpec 校验后执行）。
 */

export type TaskGraphChangeLine =
  | { kind: 'add_node'; name: string; id: string }
  | { kind: 'update_node'; id: string; fields: string }
  | { kind: 'remove_node'; id: string }
  | { kind: 'add_edge'; source: string; target: string }
  | { kind: 'remove_edge'; source: string; target: string };

const FIELD_LABELS: Record<string, string> = {
  name: '名称',
  target: '目标',
  instruction: '指令',
  tools: '工具',
  skills: '技能',
  agent_id: '助理',
  depends_on: '依赖',
};

/** 把审批 payload 里的 changes_json 投影成可读行；解析失败返回 null 让卡片回退原始 JSON。 */
export function parseGraphChangeLines(argumentsValue: unknown): TaskGraphChangeLine[] | null {
  if (typeof argumentsValue !== 'object' || argumentsValue === null) return null;
  const args = argumentsValue as Record<string, unknown>;
  const raw = args.changes_json;
  if (typeof raw !== 'string') return null;
  let changes: unknown;
  try {
    changes = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!Array.isArray(changes)) return null;

  const lines: TaskGraphChangeLine[] = [];
  for (const item of changes) {
    if (typeof item !== 'object' || item === null) return null;
    const c = item as Record<string, unknown>;
    switch (c.op) {
      case 'add_node': {
        const node = (c.node ?? {}) as Record<string, unknown>;
        const id = typeof node.id === 'string' ? node.id : '';
        const name = typeof node.name === 'string' && node.name ? node.name : id;
        if (!id) return null;
        lines.push({ kind: 'add_node', id, name });
        break;
      }
      case 'update_node': {
        if (typeof c.id !== 'string') return null;
        const changed = Object.keys(FIELD_LABELS).filter(
          (key) => key in c && c[key] !== undefined && c[key] !== null,
        );
        const fields = changed.map((key) => FIELD_LABELS[key]).join('、');
        lines.push({ kind: 'update_node', id: c.id, fields: fields || '内容' });
        break;
      }
      case 'remove_node':
        if (typeof c.id !== 'string') return null;
        lines.push({ kind: 'remove_node', id: c.id });
        break;
      case 'add_edge':
      case 'remove_edge': {
        if (typeof c.source !== 'string' || typeof c.target !== 'string') return null;
        lines.push({
          kind: c.op,
          source: c.source,
          target: c.target,
        });
        break;
      }
      default:
        return null;
    }
  }
  return lines;
}

/** 把可读行渲染成单行中文描述，供卡片直接列出。 */
export function describeGraphChange(
  line: TaskGraphChangeLine,
  t: (zh: string, en: string) => string,
): string {
  switch (line.kind) {
    case 'add_node':
      return t(`新增节点「${line.name}」`, `Add node "${line.name}"`);
    case 'update_node':
      return t(`修改节点 ${line.id} 的${line.fields}`, `Update ${line.fields} of node ${line.id}`);
    case 'remove_node':
      return t(`删除节点 ${line.id}`, `Remove node ${line.id}`);
    case 'add_edge':
      return t(`新增依赖 ${line.source} → ${line.target}`, `Add dependency ${line.source} → ${line.target}`);
    case 'remove_edge':
      return t(`移除依赖 ${line.source} → ${line.target}`, `Remove dependency ${line.source} → ${line.target}`);
  }
}
