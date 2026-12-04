import type { KeyboardEventHandler } from 'react';
import { Search, X } from 'lucide-react';
import { cn } from '@/lib/cn';
import { Input } from './Input';
import { RowActionIcon } from './RowAction';
import { useI18n } from '@/i18n/locale';

type Props = {
  value: string;
  onChange(value: string): void;
  placeholder: string;
  ariaLabel: string;
  /** 清空按钮的回调；默认只清空 value。 */
  onClear?(): void;
  onKeyDown?: KeyboardEventHandler<HTMLInputElement>;
  /** 外层宽度类，默认自适应占满一行。 */
  className?: string;
  /** 面板头部等固定宽度容器内使用：允许收窄，避免最小宽度撑破容器。 */
  fluid?: boolean;
};

// 列表页统一搜索框：左侧放大镜，有内容时右侧出现清空按钮。
export function SearchInput({
  value,
  onChange,
  placeholder,
  ariaLabel,
  onClear,
  onKeyDown,
  className,
  fluid = false,
}: Props) {
  const { tr } = useI18n();
  const clear = onClear ?? (() => onChange(''));
  return (
    <div className={cn('relative flex-1', fluid ? 'min-w-0' : 'min-w-[15rem]', className)}>
      <Search
        size={13}
        aria-hidden
        className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-zinc-500"
      />
      <Input
        type="search"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={onKeyDown}
        placeholder={placeholder}
        aria-label={ariaLabel}
        size="sm"
        className="h-8 rounded-md pl-8 pr-8 [&::-webkit-search-cancel-button]:appearance-none"
      />
      {value === '' ? null : (
        <RowActionIcon
          icon={X}
          label={tr('清空搜索', 'Clear search')}
          onClick={() => clear()}
          className="absolute right-0.5 top-1/2 -translate-y-1/2"
        />
      )}
    </div>
  );
}
