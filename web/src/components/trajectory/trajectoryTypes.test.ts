/**
 * 轨迹投影纯函数测试：验证轮次分组、轨道归类、时间条几何与耗时格式化。
 * 纯数据变换，无 mock、无执行缝打桩。
 */
import { describe, expect, it } from 'vitest';
import {
  buildTimelineBars,
  formatDuration,
  groupByTurns,
  kindLabel,
  trackOf,
  type TrajectoryEvent,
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
  it('耗时 <1s 显示 ms，否则显示 s', () => {
    expect(formatDuration(undefined)).toBe('');
    expect(formatDuration(500)).toBe('500ms');
    expect(formatDuration(2500)).toBe('2.50s');
  });

  it('徽章标签：工具用名称，其余用类型', () => {
    expect(kindLabel(ev({ key: 'x', type: 'tool', name: 'search_logs' }))).toBe('search_logs');
    expect(kindLabel(ev({ key: 'x', type: 'user' }))).toBe('user');
    expect(kindLabel(ev({ key: 'x', type: 'assistant' }))).toBe('message');
  });
});
