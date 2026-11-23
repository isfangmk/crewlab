/**
 * 轨迹投影纯函数测试：验证轮次分组、轨道归类、时间条几何与耗时格式化。
 * 纯数据变换，无 mock、无执行缝打桩。
 */
import { describe, expect, it } from 'vitest';
import {
  buildTimelineBars,
  EMPTY_TRAJECTORY_FILTER,
  formatDuration,
  formatTimestamp,
  groupByTurns,
  kindLabel,
  matchesTrajectoryFilter,
  statusOf,
  trackOf,
  type TrajectoryEvent,
  type TrajectoryFilter,
} from './trajectoryTypes';

function ev(overrides: Partial<TrajectoryEvent> & { key: string }): TrajectoryEvent {
  return { id: overrides.key, ts: 0, type: 'tool', ...overrides };
}

describe('groupByTurns', () => {
  it('每条 user 开一轮，user 归入新轮', () => {
    const events = [
      ev({ key: 'u1', type: 'user', text: '问题1' }),
      ev({ key: 't1', type: 'tool', text: '工具1' }),
      ev({ key: 'u2', type: 'user', text: '问题2' }),
      ev({ key: 'a1', type: 'assistant', text: '答复2' }),
    ];
    const turns = groupByTurns(events);
    expect(turns).toHaveLength(2);
    expect(turns[0].events.map((e) => e.key)).toEqual(['u1', 't1']);
    expect(turns[1].events.map((e) => e.key)).toEqual(['u2', 'a1']);
  });

  it('首条 user 之前的事件归入第 0 轮', () => {
    const events = [
      ev({ key: 'a0', type: 'assistant', text: '开场' }),
      ev({ key: 'u1', type: 'user', text: '问题' }),
    ];
    const turns = groupByTurns(events);
    expect(turns).toHaveLength(2);
    expect(turns[0].events.map((e) => e.key)).toEqual(['a0']);
    expect(turns[1].events.map((e) => e.key)).toEqual(['u1']);
  });

  it('空事件返回空轮次', () => {
    expect(groupByTurns([])).toEqual([]);
  });
});

describe('trackOf', () => {
  it('user → input，thinking/assistant → model，其余 → tools', () => {
    expect(trackOf('user')).toBe('input');
    expect(trackOf('thinking')).toBe('model');
    expect(trackOf('assistant')).toBe('model');
    expect(trackOf('tool')).toBe('tools');
    expect(trackOf('artifact')).toBe('tools');
    expect(trackOf('done')).toBe('tools');
  });
});

describe('buildTimelineBars', () => {
  it('所有事件都生成条：带耗时的按区间画，瞬时事件给最小宽度，位置按相对时间铺满 0-100%', () => {
    const events = [
      ev({ key: 'u', type: 'user', ts: 0, durationMs: 0 }),
      ev({ key: 't1', type: 'tool', ts: 100, durationMs: 100, name: 'a' }),
      ev({ key: 't2', type: 'tool', ts: 300, durationMs: 100, name: 'b' }),
    ];
    const bars = buildTimelineBars(events);
    expect(bars).toHaveLength(3);
    // 时间跨度由带时长的事件决定：max(300+100)-min(100)=300ms
    // user 是瞬时事件 → Input 轨也有最小宽度标记条
    expect(bars[0]).toMatchObject({ key: 'u', track: 'input', left: 0 });
    expect(bars[0].width).toBeGreaterThanOrEqual(1.2);
    expect(bars[1]).toMatchObject({ key: 't1', track: 'tools' });
    expect(bars[1].left).toBeCloseTo(0, 5);
    expect(bars[1].width).toBeCloseTo(100 / 3, 5);
    expect(bars[2]).toMatchObject({ key: 't2', track: 'tools' });
    expect(bars[2].left).toBeCloseTo(200 / 3, 5);
    expect(bars[2].width).toBeCloseTo(100 / 3, 5);
  });

  it('只有瞬时事件时也能铺开，不会出现空轨', () => {
    const bars = buildTimelineBars([
      ev({ key: 'u1', type: 'user', ts: 0 }),
      ev({ key: 'u2', type: 'user', ts: 400 }),
    ]);
    expect(bars).toHaveLength(2);
    expect(bars.every((b) => b.width >= 1.2)).toBe(true);
    expect(bars[0].track).toBe('input');
  });

  it('瞬时事件给最小可见宽度且不越过右边界', () => {
    const bars = buildTimelineBars([
      ev({ key: 't1', type: 'tool', ts: 100, durationMs: 1 }),
      ev({ key: 't2', type: 'tool', ts: 9999, durationMs: 1 }),
    ]);
    expect(bars[0].width).toBeGreaterThanOrEqual(1.2);
    expect(bars[1].left + bars[1].width).toBeLessThanOrEqual(100.0001);
  });
});

describe('formatDuration / kindLabel', () => {
  it('耗时 <1s 显示 ms，否则秒保留一位小数（与对话侧一致）', () => {
    expect(formatDuration(undefined)).toBe('');
    expect(formatDuration(500)).toBe('500ms');
    expect(formatDuration(1000)).toBe('1.0s');
    expect(formatDuration(2500)).toBe('2.5s');
    expect(formatDuration(10310)).toBe('10.3s');
  });

  it('徽章标签：工具用名称，其余用类型', () => {
    expect(kindLabel(ev({ key: 'x', type: 'tool', name: 'search_logs' }))).toBe('search_logs');
    expect(kindLabel(ev({ key: 'x', type: 'user' }))).toBe('user');
    expect(kindLabel(ev({ key: 'x', type: 'assistant' }))).toBe('message');
  });
});

describe('formatTimestamp / statusOf', () => {
  it('真实发生时间按 YYYY/MM/DD HH:MM:SS 展示（本地时区）', () => {
    const at = (s: string) => new Date(s).getTime();
    expect(formatTimestamp(ev({ key: 'x', wallTime: at('2026-11-22T11:02:41') })))
      .toBe('2026/11/22 11:02:41');
    expect(formatTimestamp(ev({ key: 'x', wallTime: at('2026-01-05T09:07:03') })))
      .toBe('2026/01/05 09:07:03');
  });

  it('状态：用户输入无状态；文本流式有状态；工具/完成/错误有状态', () => {
    expect(statusOf(ev({ key: 'x', type: 'user' }))).toBe(null);
    // 思考/正文：显式 running/success/error（流入中/收口）优先透出
    expect(statusOf(ev({ key: 'x', type: 'thinking', status: 'running' }))).toBe('running');
    expect(statusOf(ev({ key: 'x', type: 'assistant', status: 'success' }))).toBe('success');
    expect(statusOf(ev({ key: 'x', type: 'assistant', status: 'error' }))).toBe('error');
    expect(statusOf(ev({ key: 'x', type: 'tool', status: 'timeout', durationMs: 1 }))).toBe('timeout');
    expect(statusOf(ev({ key: 'x', type: 'error' }))).toBe('error');
    expect(statusOf(ev({ key: 'x', type: 'done' }))).toBe('success');
    expect(statusOf(ev({ key: 'x', type: 'tool' }))).toBe('running');
    expect(statusOf(ev({ key: 'x', type: 'tool', durationMs: 100 }))).toBe('success');
    // artifact / approval 是瞬时事件、天然无耗时，不能因缺 durationMs 被误判为进行中
    expect(statusOf(ev({ key: 'x', type: 'artifact' }))).toBe('success');
    expect(statusOf(ev({ key: 'x', type: 'approval' }))).toBe('success');
  });
});

describe('matchesTrajectoryFilter', () => {
  const at = (s: string) => new Date(s).getTime();
  // 同一本地日期，避免时区换算影响断言。
  const events = [
    ev({ key: 'u', type: 'user', ts: 0, wallTime: at('2026-11-22T11:02:00'), text: '排查内存' }),
    ev({ key: 't1', type: 'tool', ts: 1500, wallTime: at('2026-11-22T11:03:00'), name: 'query_metric', status: 'error', durationMs: 120 }),
    ev({ key: 't2', type: 'tool', ts: 2500, wallTime: at('2026-11-22T11:04:00'), name: 'query_metric', status: 'success', durationMs: 200 }),
    ev({ key: 'a', type: 'assistant', ts: 3000, wallTime: at('2026-11-22T11:05:00'), text: '完成', durationMs: 300 }),
  ];
  const f = (over: Partial<TrajectoryFilter>): TrajectoryFilter => ({ ...EMPTY_TRAJECTORY_FILTER, ...over });

  it('空筛选不过滤任何事件', () => {
    expect(events.filter((e) => matchesTrajectoryFilter(e, EMPTY_TRAJECTORY_FILTER))).toHaveLength(4);
  });

  it('按文本过滤（kind/正文/名称）', () => {
    expect(events.filter((e) => matchesTrajectoryFilter(e, f({ text: '内存' }))).map((e) => e.key))
      .toEqual(['u']);
    expect(events.filter((e) => matchesTrajectoryFilter(e, f({ text: 'query_metric' }))).map((e) => e.key))
      .toEqual(['t1', 't2']);
  });

  it('按状态过滤', () => {
    expect(events.filter((e) => matchesTrajectoryFilter(e, f({ status: 'error' }))).map((e) => e.key))
      .toEqual(['t1']);
    // t2 工具成功；a 正文带 durationMs 且无显式状态 → 推导为 success
    expect(events.filter((e) => matchesTrajectoryFilter(e, f({ status: 'success' }))).map((e) => e.key))
      .toEqual(['t2', 'a']);
  });

  it('按时间范围过滤（自定义 from/to，真实发生时间）', () => {
    expect(events.filter((e) => matchesTrajectoryFilter(e, f({
      timePreset: 'custom', from: '2026-11-22T11:02', to: '2026-11-22T11:04',
    }))).map((e) => e.key)).toEqual(['u', 't1', 't2']);
    // 只给下界
    expect(events.filter((e) => matchesTrajectoryFilter(e, f({
      timePreset: 'custom', from: '2026-11-22T11:03:30',
    }))).map((e) => e.key)).toEqual(['t2', 'a']);
  });

  it('时间预设 today/7d/30d 按当前时间算范围，all 不过滤', () => {
    const now = new Date();
    const todayEvent = ev({ key: 'now', type: 'user', wallTime: now.getTime(), text: '刚刚' });
    expect(matchesTrajectoryFilter(todayEvent, f({ timePreset: 'today' }))).toBe(true);
    expect(matchesTrajectoryFilter(todayEvent, f({ timePreset: 'all' }))).toBe(true);
    const old = ev({ key: 'old', type: 'user', wallTime: now.getTime() - 20 * 86400_000 });
    expect(matchesTrajectoryFilter(old, f({ timePreset: '7d' }))).toBe(false);
    expect(matchesTrajectoryFilter(old, f({ timePreset: '30d' }))).toBe(true);
  });

  it('文本 + 状态 + 时间可组合', () => {
    expect(events.filter((e) => matchesTrajectoryFilter(e, f({
      text: 'query_metric', status: 'error', timePreset: 'custom',
      from: '2026-11-22T11:00', to: '2026-11-22T11:05',
    }))).map((e) => e.key)).toEqual(['t1']);
  });

  it('无墙钟时刻的事件在时间范围条件下被排除，纯文本/状态不受影响', () => {
    const noWall = ev({ key: 'x', type: 'tool', ts: 100, name: 'query_metric', status: 'error' });
    expect(matchesTrajectoryFilter(noWall, f({ timePreset: 'custom', from: '2026-11-22T11:00' }))).toBe(false);
    expect(matchesTrajectoryFilter(noWall, f({ text: 'query_metric', status: 'error' }))).toBe(true);
  });
});
