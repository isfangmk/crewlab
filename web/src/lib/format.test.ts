/**
 * 耗时格式化单一口径测试：<1s 用毫秒，≥1s 秒保留一位小数。
 * 对话气泡与运行轨迹账本共用此函数，确保两侧展示一致。
 */
import { describe, expect, it } from 'vitest';
import { formatDurationMs, secondsOneDecimal } from './format';

describe('formatDurationMs', () => {
  it('空值与非法值不显示', () => {
    expect(formatDurationMs(undefined)).toBe('');
    expect(formatDurationMs(null)).toBe('');
    expect(formatDurationMs(Number.NaN)).toBe('');
  });

  it('不足 1 秒显示毫秒', () => {
    expect(formatDurationMs(0)).toBe('0ms');
    expect(formatDurationMs(469)).toBe('469ms');
    expect(formatDurationMs(999)).toBe('999ms');
  });

  it('1 秒及以上显示秒，固定一位小数', () => {
    expect(formatDurationMs(1000)).toBe('1.0s');
    expect(formatDurationMs(2500)).toBe('2.5s');
    expect(formatDurationMs(10310)).toBe('10.3s');
    expect(formatDurationMs(46900)).toBe('46.9s');
  });

  it('secondsOneDecimal 供句子复用，与 formatDurationMs 同一小数口径', () => {
    expect(secondsOneDecimal(10310)).toBe('10.3');
    expect(secondsOneDecimal(2453)).toBe('2.5');
    expect(secondsOneDecimal(1000)).toBe('1.0');
  });
});
