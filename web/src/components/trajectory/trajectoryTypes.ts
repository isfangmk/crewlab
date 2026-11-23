/**
 * 运行轨迹事件类型与纯投影函数。
 *
 * 轨迹是会话事件流的只读投影：不新增事件语义，只把 SSE 帧归一成统一形状，
 * 再由组件渲染成 deepseek 风格的时间轴 / 账本 / 检查器。
 */

export type TrajectoryEventType =
  | 'user'
  | 'thinking'
  | 'assistant'
  | 'tool'
  | 'approval'
  | 'artifact'
  | 'error'
  | 'done';

export type TrajectoryStatus = 'running' | 'success' | 'error' | 'timeout' | 'pending';

export type TrajectoryEvent = {
  /** 内部去重键（不渲染）：delta 按 message 合并、工具按 call_id 合并。 */
  key: string;
  id: string;
  ts: number;
  /** 事件真实发生时间（epoch ms）：服务端时戳优先，否则取浏览器接收时刻。 */
  wallTime?: number;
  type: TrajectoryEventType;
  status?: TrajectoryStatus;
  toolCallId?: string;
  name?: string;
  title?: string;
  text?: string;
  input?: unknown;
  output?: unknown;
  durationMs?: number;
  startedAt?: string;
  endedAt?: string;
  messageId?: string;
  raw?: unknown;
};

export type TrajectoryTurn = {
  index: number;
  events: TrajectoryEvent[];
};

/** 每条 user 事件开一轮；首条 user 之前的事件归入第 0 轮（历史 seed 场景）。 */
export function groupByTurns(events: TrajectoryEvent[]): TrajectoryTurn[] {
  const turns: TrajectoryTurn[] = [];
  let current: TrajectoryTurn | null = null;
  for (const e of events) {
    if (e.type === 'user' || current === null) {
      current = { index: turns.length, events: [] };
      turns.push(current);
    }
    current.events.push(e);
  }
  return turns;
}

/** 事件归属于哪条轨道：与 Overview 三轨一一对应。 */
export type TrajectoryTrack = 'input' | 'model' | 'tools';

export function trackOf(type: TrajectoryEventType): TrajectoryTrack {
  if (type === 'user') return 'input';
  if (type === 'thinking' || type === 'assistant') return 'model';
  return 'tools';
}

export type TimelineBar = {
  key: string;
  track: TrajectoryTrack;
  left: number;
  width: number;
  title: string;
};

/**
 * 由事件构造三轨时间条。
 * 所有事件都画条：带 durationMs 的按真实区间画，瞬时事件（user/done 等 duration=0）
 * 用最小宽度画成标记点，保证 Input / Model / Tools 三轨都有内容、不会出现空轨。
 * 时间跨度由带时长的事件决定，避免瞬时事件把轴拉长。
 */
export function buildTimelineBars(events: TrajectoryEvent[]): TimelineBar[] {
  if (events.length === 0) return [];
  const timed = events.filter((e) => (e.durationMs ?? 0) > 0);
  // 全为瞬时事件时退化为用事件序号铺开，保证仍可见。
  const start = timed.length > 0 ? Math.min(...timed.map((e) => e.ts)) : Math.min(...events.map((e) => e.ts));
  const end = timed.length > 0
    ? Math.max(...timed.map((e) => e.ts + (e.durationMs ?? 0)))
    : Math.max(...events.map((e) => e.ts)) + STEP_FALLBACK;
  const span = Math.max(end - start, 1);
  const MIN_PCT = 1.2;
  return events.map((e) => {
    // 先定宽度（瞬时事件给最小标记宽度），再把 left 夹进 [0, 100-width]，
    // 保证最右侧的瞬时条也不会越过右边界。
    const width = Math.min(Math.max(((e.durationMs ?? 0) / span) * 100, MIN_PCT), 100);
    const left = Math.max(0, Math.min(100 - width, ((e.ts - start) / span) * 100));
    return {
      key: e.key,
      track: trackOf(e.type),
      left,
      width,
      title: e.title || e.name || e.text || e.type,
    };
  });
}

/** 全瞬时事件时给时间轴一个人为跨度，避免 span=1 把条全挤在最左。 */
const STEP_FALLBACK = 400;

/** 毫秒耗时展示：与对话侧同一口径（<1s 用 ms，否则秒保留一位小数）。 */
export { formatDurationMs as formatDuration } from '@/lib/format';

/** 事件真实发生时间展示：YYYY/MM/DD HH:MM:SS（本地时区）；无时戳留空，不造假。 */
export function formatTimestamp(e: TrajectoryEvent): string {
  if (e.wallTime == null) return '';
  const d = new Date(e.wallTime);
  if (Number.isNaN(d.getTime())) return '';
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}/${pad(d.getMonth() + 1)}/${pad(d.getDate())} ` +
    `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

/**
 * 事件状态：流式文本（思考/正文）有进行中/成功/失败语义，用户输入没有。
 * 显式 status 优先（recorder 在流入中置 running、done/error 收口）；
 * 否则 error/done 由类型推导；仅工具以「无耗时」判进行中（跑完才有耗时），
 * artifact/approval 等瞬时事件没有耗时是常态，不能因此误判为进行中。
 */
export function statusOf(e: TrajectoryEvent): TrajectoryStatus | null {
  if (e.type === 'user') return null;
  if (e.status) return e.status;
  if (e.type === 'error') return 'error';
  if (e.type === 'done') return 'success';
  if (e.type === 'tool' && (e.durationMs == null || e.durationMs === 0)) return 'running';
  return 'success';
}

/** 状态中文/英文标签。 */
export function statusLabel(s: TrajectoryStatus, t: (zh: string, en: string) => string): string {
  switch (s) {
    case 'success': return t('成功', 'success');
    case 'error': return t('错误', 'error');
    case 'timeout': return t('超时', 'timeout');
    case 'running': return t('进行中', 'running');
    case 'pending': return t('待处理', 'pending');
  }
}

/** 时间范围预设，与会话列表一致。 */
export type TrajectoryTimePreset = 'all' | 'today' | '7d' | '30d' | 'custom';

/**
 * 轨迹筛选条件（与会话列表一致）：搜索框只做文本，状态/时间范围由独立控件设置。
 * - text：搜索框文本（匹配 kind / 正文 / 名称 / 标题）
 * - status：状态筛选，'' 表示全部
 * - timePreset：时间范围预设
 * - from/to：自定义范围的 datetime-local 字符串（YYYY-MM-DDTHH:mm）
 */
export type TrajectoryFilter = {
  text: string;
  status: TrajectoryStatus | '';
  timePreset: TrajectoryTimePreset;
  from: string;
  to: string;
};

export const EMPTY_TRAJECTORY_FILTER: TrajectoryFilter = {
  text: '', status: '', timePreset: 'all', from: '', to: '',
};

/** 按预设算出时间范围下界/上界（epoch ms）；custom 用 from/to；all 返回 null/null。 */
export function timeRangeOf(f: TrajectoryFilter): { from: number | null; to: number | null } {
  const now = Date.now();
  if (f.timePreset === 'custom') return { from: parseLocalInput(f.from), to: parseLocalInput(f.to) };
  if (f.timePreset === 'today') {
    const d = new Date(now); d.setHours(0, 0, 0, 0);
    return { from: d.getTime(), to: now };
  }
  if (f.timePreset === '7d') return { from: now - 7 * 86400_000, to: now };
  if (f.timePreset === '30d') return { from: now - 30 * 86400_000, to: now };
  return { from: null, to: null };
}

/** 把 datetime-local 字符串解析成本地 epoch ms，非法/空返回 null。 */
function parseLocalInput(value: string): number | null {
  if (!value) return null;
  const t = new Date(value).getTime();
  return Number.isNaN(t) ? null : t;
}

/** 按筛选条件过滤轮次：只保留命中事件与含命中事件的轮次（账本与统计共用同一份）。 */
export function filterTurns(turns: TrajectoryTurn[], f: TrajectoryFilter): TrajectoryTurn[] {
  return turns
    .map((turn) => ({ ...turn, events: turn.events.filter((e) => matchesTrajectoryFilter(e, f)) }))
    .filter((turn) => turn.events.length > 0);
}

/** 事件是否命中筛选：文本 / 状态 / 时间范围，三者独立且可组合。 */
export function matchesTrajectoryFilter(e: TrajectoryEvent, f: TrajectoryFilter): boolean {
  const q = f.text.trim().toLowerCase();
  if (q && !`${kindLabel(e)} ${e.text ?? ''} ${e.title ?? ''} ${e.name ?? ''}`.toLowerCase().includes(q)) return false;
  if (f.status && statusOf(e) !== f.status) return false;
  const { from, to } = timeRangeOf(f);
  if ((from != null || to != null) && e.wallTime == null) return false;
  if (from != null && e.wallTime! < from) return false;
  if (to != null && e.wallTime! > to) return false;
  return true;
}

/** kind 徽章的短标签。 */
export function kindLabel(e: TrajectoryEvent): string {
  switch (e.type) {
    case 'user':
      return 'user';
    case 'thinking':
      return 'thinking';
    case 'assistant':
      return 'message';
    case 'tool':
      return e.name || 'tool';
    case 'approval':
      return 'approval';
    case 'artifact':
      return 'artifact';
    case 'error':
      return 'error';
    case 'done':
      return 'done';
  }
}
