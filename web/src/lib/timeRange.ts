/** 列表页通用时间筛选：预设或自定义范围，统一转成 ISO 供 *_from / *_to 查询。 */
export type TimePreset = 'all' | 'today' | '7d' | '30d' | 'custom';

function toIso(date: Date): string {
  return date.toISOString();
}

function startOfLocalDay(d = new Date()): Date {
  const x = new Date(d);
  x.setHours(0, 0, 0, 0);
  return x;
}

/** 预设区间；`custom` 需由调用方用起止输入框解析。 */
export function rangeForPreset(preset: TimePreset): { from?: string; to?: string } {
  if (preset === 'all') return {};
  const now = new Date();
  if (preset === 'today') {
    return { from: toIso(startOfLocalDay(now)), to: toIso(now) };
  }
  if (preset === '7d') {
    return { from: toIso(new Date(now.getTime() - 7 * 24 * 60 * 60 * 1000)), to: toIso(now) };
  }
  if (preset === '30d') {
    return { from: toIso(new Date(now.getTime() - 30 * 24 * 60 * 60 * 1000)), to: toIso(now) };
  }
  return {};
}

/** 列表页统一的时间范围解析结果；from/to 为带时区 ISO，可直接给后端。 */
export type ResolvedRange = { from?: string; to?: string };

/** 自定义范围是否填了任一边（用于胶囊回显具体起止时间）。 */
export function hasCustomTime(
  preset: TimePreset,
  customFrom: string,
  customTo: string,
): boolean {
  return preset === 'custom' && (customFrom !== '' || customTo !== '');
}

/** 自定义范围是否只填了一边（用于空态提示，不发请求）。 */
export function isCustomIncomplete(
  preset: TimePreset,
  customFrom: string,
  customTo: string,
): boolean {
  return preset === 'custom' && (customFrom === '' || customTo === '');
}

/** 统一解析列表页时间范围，收口「预设/自定义」两条路径：
 *  - 自定义起止未填全返回 null，调用方据此显示「补齐时间」空态且不发请求；
 *  - 自定义起始晚于结束抛统一错误；
 *  - 预设走 rangeForPreset。
 *  5 个列表页都调它，避免各自判断「填没填全」而行为漂移（未填就报「时间不能为空」）。 */
export function resolveTimeRange(
  preset: TimePreset,
  customFrom: string,
  customTo: string,
  tr?: (zh: string, en: string) => string,
  presetResolver: (p: TimePreset) => ResolvedRange = rangeForPreset,
): ResolvedRange | null {
  if (preset !== 'custom') return presetResolver(preset);
  if (customFrom === '' || customTo === '') return null;
  const from = parseLocalDateTime(customFrom);
  const to = parseLocalDateTime(customTo);
  if (from > to) {
    throw new Error(tr
      ? tr('开始时间不能晚于结束时间', 'Start time cannot be later than end time')
      : '开始时间不能晚于结束时间');
  }
  return { from, to };
}

/** datetime-local 是无时区的本地时间，转成带时区的 ISO 再交给后端。 */
export function parseLocalDateTime(value: string): string {
  if (value === '') {
    throw new Error('时间不能为空');
  }
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) {
    throw new Error(`非法时间: ${value}`);
  }
  return d.toISOString();
}
