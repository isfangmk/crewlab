// SourcesBlock — 回答引用来源展示：紧凑列表（标题 + 链接 + 块序号）。
//
// 来源是后端权威数据：正文消息落库时由落库器从本回合检索结果抽取、写入 sources_json，
// 前端只读 message.sources 渲染，不再从工具卡现算，也不跨消息猜数据关系。
// 正文里的 [n] 角标指向此列表第 n 条；列表项 id 为 cite-source-<n>，供角标点击定位。
import { BookOpen } from 'lucide-react';
import type { SourceItem } from '@/api/chat';
import { useI18n } from '@/i18n/locale';
import { cn } from '@/lib/cn';

/** 与正文 [n] 角标一一对应的列表项 id（n 从 1 开始）。 */
export function sourceAnchor(n: number): string {
  return `cite-source-${n}`;
}

/** 回答末尾的引用来源列表：只列标题/链接/块序号，不再展示知识正文摘录。 */
export function SourceList({
  sources,
  className,
}: {
  sources: SourceItem[];
  className?: string;
}) {
  const { tr } = useI18n();
  if (sources.length === 0) return null;
  return (
    <section
      className={cn('rounded-lg border border-zinc-800/60 bg-zinc-900/30 px-3 py-2', className)}
      aria-label={tr('引用来源', 'References')}
    >
      <div className="mb-2 flex items-center gap-1.5 text-[11px] font-medium text-zinc-300">
        <BookOpen size={12} className="text-zinc-500" />
        {tr('引用来源', 'References')}
        <span className="text-[10px] text-zinc-500">{tr(`共 ${sources.length} 条`, `${sources.length}`)}</span>
      </div>
      <ol className="space-y-1">
        {sources.map((s, i) => (
          <li
            key={s.key}
            id={sourceAnchor(i + 1)}
            className="flex items-baseline gap-2 rounded px-1 py-0.5 scroll-mt-20"
          >
            <span className="shrink-0 font-sans text-[10px] text-zinc-500">[{i + 1}]</span>
            {s.href !== undefined && s.href !== '' ? (
              <a
                href={s.href}
                className="truncate text-[12px] text-info hover:underline"
                target={s.href.startsWith('http') ? '_blank' : undefined}
                rel={s.href.startsWith('http') ? 'noreferrer' : undefined}
              >
                {s.title}
              </a>
            ) : (
              <span className="truncate text-[12px] text-zinc-200">{s.title}</span>
            )}
            <span className="ml-auto flex shrink-0 items-center gap-1.5 font-sans text-[10px] text-zinc-500">
              {s.chunkIndex !== undefined && (
                <span>{tr(`第 ${s.chunkIndex + 1} 块`, `chunk ${s.chunkIndex + 1}`)}</span>
              )}
            </span>
          </li>
        ))}
      </ol>
    </section>
  );
}
