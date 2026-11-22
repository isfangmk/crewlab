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

/** 毫秒耗时展示：<1s 显示 ms，否则显示 s（最多两位小数）。 */
export function formatDuration(ms: number | undefined): string {
  if (ms == null) return '';
  if (ms < 1000) return `${ms}ms`;
  return `${(ms / 1000).toFixed(2)}s`;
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
