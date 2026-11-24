// 最近一回合/运行状态的文案与色调：会话列表与可观测页曾各写一张表，
// 四个状态的 tone 完全一致，仅「成功/正常」「Failed/Error」两处文案不同，
// 收口到一张主表 + 按页覆盖，避免状态映射漂移。

import type { StatusTone } from '@/components/ui/StatusPill';

export type TurnStatusMeta = { tone: StatusTone; zh: string; en: string };

const BASE: Record<string, TurnStatusMeta> = {
  ok: { tone: 'ok', zh: '成功', en: 'OK' },
  error: { tone: 'danger', zh: '失败', en: 'Failed' },
  stopped: { tone: 'warn', zh: '已停止', en: 'Stopped' },
  running: { tone: 'info', zh: '进行中', en: 'Running' },
};

/** 取状态文案；可按页覆盖个别字段（如 ok→正常、error.en→Error）。 */
export function turnStatus(
  status: string,
  overrides?: Record<string, Partial<TurnStatusMeta>>,
): TurnStatusMeta | undefined {
  const base = BASE[status];
  if (base === undefined) return undefined;
  return { ...base, ...overrides?.[status] };
}
