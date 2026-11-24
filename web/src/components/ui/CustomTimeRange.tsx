// 自定义时间范围的起止输入：4 个列表页曾各写一份（开始 → 结束），
// 只有前置标签与重置页码回调不同，收口于此保证日期输入口径一致。

import { useI18n } from '@/i18n/locale';
import { Input } from './Input';

export function CustomTimeRange({
  from,
  to,
  onFromChange,
  onToChange,
  label,
}: {
  from: string;
  to: string;
  onFromChange: (value: string) => void;
  onToChange: (value: string) => void;
  label?: string;
}) {
  const { tr } = useI18n();
  const inputs = (
    <>
      <Input
        type="datetime-local"
        aria-label={tr('开始时间', 'Start')}
        value={from}
        onChange={(e) => onFromChange(e.target.value)}
        className="h-8 w-[12.5rem] text-[12px]"
      />
      <span aria-hidden className="text-[11px] text-zinc-600">→</span>
      <Input
        type="datetime-local"
        aria-label={tr('结束时间', 'End')}
        value={to}
        onChange={(e) => onToChange(e.target.value)}
        className="h-8 w-[12.5rem] text-[12px]"
      />
    </>
  );
  return label !== undefined ? (
    <span className="ml-2 inline-flex items-center gap-1.5">
      <span className="text-[11px] text-zinc-500">{label}</span>
      {inputs}
    </span>
  ) : (
    inputs
  );
}
