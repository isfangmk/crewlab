import { getLocale } from '@/i18n/locale';
import { getSystemTimeZoneIdIfLoaded } from '@/store/systemTimezone';

// Map our app-locale tag onto the Intl BCP-47 locale used by the
// Date / Number formatters. We use the APP locale (operator's
// explicit pick) instead of the browser locale because the operator
// may run a Chinese OS but want English dates in the product.
function intlLocale(): string {
  return getLocale() === 'en-US' ? 'en-US' : 'zh-CN';
}

function asDate(input: string | number | Date): Date {
  const t = typeof input === 'string' || typeof input === 'number' ? new Date(input) : input;
  if (Number.isNaN(t.getTime())) {
    throw new Error(`非法时间: ${String(input)}`);
  }
  return t;
}

export function formatBytes(b: number): string {
  if (Number.isNaN(b)) {
    throw new Error('非法字节数');
  }
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let v = Math.abs(b);
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v.toFixed(v < 10 ? 2 : 1)} ${units[i]}`;
}

/** 格式化为系统时区下的本地日期时间。列表里的时间统一用它，不提供相对时间。 */
export function fullDateTime(input: string | number | Date): string {
  const t = asDate(input);
  // 系统时区未加载（免登录分享页等）时回退浏览器本地时区，不能把页面炸白
  const timeZone = getSystemTimeZoneIdIfLoaded();
  return t.toLocaleString(intlLocale(), timeZone ? { timeZone } : undefined);
}

/** datetime-local 值转筛选条件里的紧凑展示，本地时区精确到分钟。 */
export function formatDateTimeLocal(value: string): string {
  if (value === '') return '—';
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}/${pad(d.getMonth() + 1)}/${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/**
 * 耗时展示统一口径：<1s 用毫秒，≥1s 秒保留一位小数。
 * 对话气泡与运行轨迹账本共用，避免两处各自实现导致小数位漂移。
 */

/** 秒部分保留一位小数（如 10310ms → "10.3"），供"思考了 X 秒"等句子复用。 */
export function secondsOneDecimal(ms: number): string {
  return (ms / 1000).toFixed(1);
}

/** 耗时格式化口径：空值占位、单位前空格、超过多少秒改用分秒。 */
export type DurationOptions = {
  empty?: string;
  unitSpace?: boolean;
  minutesAfter?: number;
};

/** 耗时统一口径：小于 1 秒给毫秒，否则秒保留一位小数（与对话耗时一致）。 */
export function formatDurationMs(
  ms: number | null | undefined,
  opt: DurationOptions = {},
): string {
  if (ms == null || Number.isNaN(ms)) return opt.empty ?? '';
  const sp = opt.unitSpace ? ' ' : '';
  if (ms < 1000) return `${ms}${sp}ms`;
  const seconds = ms / 1000;
  if (seconds < (opt.minutesAfter ?? Infinity)) return `${secondsOneDecimal(ms)}${sp}s`;
  const m = Math.floor(seconds / 60);
  return `${m}m${sp}${Math.round(seconds % 60)}s`;
}

export function formatNumber(n: number): string {
  if (Number.isNaN(n)) {
    throw new Error('非法数字');
  }
  return new Intl.NumberFormat(intlLocale()).format(n);
}
