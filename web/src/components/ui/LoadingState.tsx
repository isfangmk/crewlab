import { Loader2 } from 'lucide-react';
import { cn } from '@/lib/cn';
import { useI18n } from '@/i18n/locale';

type Props = {
  label?: string;
  className?: string;
  inline?: boolean;
};

/** 统一的加载反馈：图标与文案使用相同尺寸和节奏。 */
export function LoadingState({
  label,
  className,
  inline = false,
}: Props) {
  const { tr } = useI18n();
  return (
    <div
      role="status"
      aria-live="polite"
      className={cn(
        'flex text-[11px] text-zinc-500',
        inline ? 'items-center gap-2' : 'h-40 items-center justify-center',
        className,
      )}
    >
      <Loader2 size={12} className="animate-spin" aria-hidden />
      <span>{label ?? tr('加载中…', 'Loading…')}</span>
    </div>
  );
}
