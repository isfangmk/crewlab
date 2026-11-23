import { useEffect, useRef, useState } from 'react';
import { Brain, ChevronDown } from 'lucide-react';
import type { ChatMessage } from '@/api/chat';
import { cn } from '@/lib/cn';
import { secondsOneDecimal } from '@/lib/format';
import { useI18n } from '@/i18n/locale';

const AUTO_CLOSE_MS = 1000;

/**
 * 思考面板：对齐 Vercel AI Elements Reasoning 交互与层次。
 * 无卡片壳；流式时 shimmer 文案并展开跟滚，结束后显示真实时长并延迟收起。
 *
 * 耗时来自轨迹 recorder 注入的 thinkingDurationMs（后端 monotonic，与账本同源）：
 * 有值显示精确值，无值保留 fallback，不造假、不做本地假计时。
 */
export function ThinkingPanel({
  message,
  thinkingDurationMs,
}: {
  message: ChatMessage;
  thinkingDurationMs?: number;
}) {
  const { tr } = useI18n();
  const body = message.content ?? '';
  const pending = message.pending === true;
  const [open, setOpen] = useState(pending);
  const scrollerRef = useRef<HTMLDivElement | null>(null);
  const hasStreamedRef = useRef(pending);
  const autoClosedRef = useRef(false);

  useEffect(() => {
    if (pending) {
      hasStreamedRef.current = true;
      autoClosedRef.current = false;
      setOpen(true);
    }
  }, [pending]);

  useEffect(() => {
    if (!hasStreamedRef.current || pending || !open || autoClosedRef.current) return;
    if (body === '') return;
    const timer = window.setTimeout(() => {
      setOpen(false);
      autoClosedRef.current = true;
    }, AUTO_CLOSE_MS);
    return () => window.clearTimeout(timer);
  }, [pending, open, body]);

  useEffect(() => {
    if (!pending || !open) return;
    const el = scrollerRef.current;
    if (el === null) return;
    el.scrollTop = el.scrollHeight;
  }, [body, pending, open]);

  if (body === '' && !pending) return null;

  // 耗时来自后端 monotonic（与轨迹账本同源）；无值保留 fallback，不推算。
  const hasDuration = typeof thinkingDurationMs === 'number';
  const durationLabel = hasDuration
    ? (thinkingDurationMs! < 1000
        ? tr(`思考了 ${thinkingDurationMs} 毫秒`, `Thought for ${thinkingDurationMs} ms`)
        : tr(`思考了 ${secondsOneDecimal(thinkingDurationMs!)} 秒`, `Thought for ${secondsOneDecimal(thinkingDurationMs!)} seconds`))
    : tr('已思考片刻', 'Thought for a few seconds');
  const label = pending ? tr('思考中…', 'Thinking…') : durationLabel;

  return (
    <div className="w-full">
      <button
        type="button"
        aria-expanded={open}
        aria-label={label}
        onClick={() => setOpen((v) => !v)}
        className={cn(
          'group flex w-full items-center gap-2 py-0.5 text-left text-sm',
          'text-zinc-500 transition-colors hover:text-zinc-200',
        )}
      >
        <Brain size={16} strokeWidth={1.75} className="shrink-0" />
        {pending ? (
          <span className="thinking-shimmer">{label}</span>
        ) : (
          <span>{label}</span>
        )}
        <ChevronDown
          size={16}
          strokeWidth={1.75}
          className={cn(
            'shrink-0 transition-transform duration-200',
            open ? 'rotate-180' : 'rotate-0',
          )}
        />
      </button>

      {open ? (
        <div
          ref={scrollerRef}
          className={cn(
            'mt-3 max-h-56 overflow-y-auto',
            'text-sm leading-relaxed text-zinc-500',
            'whitespace-pre-wrap break-words',
            'anim-fade',
          )}
        >
          {body === '' && pending ? tr('组织思路…', 'Gathering thoughts…') : body}
        </div>
      ) : null}
    </div>
  );
}
