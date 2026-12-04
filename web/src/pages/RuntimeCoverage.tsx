import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  BarChart3,
  Bot,
  FileText,
  Link2,
  MessageSquare,
  RefreshCw,
  RotateCcw,
  Settings2,
  type LucideIcon,
} from 'lucide-react';
import { Modal } from '@/components/Modal';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { useI18n } from '@/i18n/locale';
import { errorText } from '@/lib/errors';
import { fullDateTime } from '@/lib/format';
import { useAssistantPage } from '@/lib/assistantPage';
import {
  ErrorBanner,
  MetricCard,
  PageHeader,
  RowAction,
  RowActionIcon,
  SearchInput,
} from '@/components/ui';
import {
  getRuntimeCoverage,
  getRuntimeCoverageFile,
  resetRuntimeCoverageFile,
  type CoverageFile,
  type CoverageFileDetail,
  type CoverageSnapshot,
} from '@/api/runtimeCoverage';

// 功能分组：按文件路径前缀归类（单一映射，页面只做展示）
type Group = { name: string; en: string; icon: LucideIcon; match: (p: string) => boolean };
const GROUPS: Group[] = [
  { name: '对话与消息', en: 'Chat & messages', icon: MessageSquare, match: (p) => p.startsWith('services/chat/') || p === 'api/chat.py' || p.includes('adk_runtime/stream_bridge') },
  { name: 'ADK 运行时', en: 'ADK runtime', icon: Bot, match: (p) => p.startsWith('adk_runtime/') },
  { name: '产出物与附件', en: 'Artifacts & attachments', icon: FileText, match: (p) => /artifact|attachment/i.test(p) },
  { name: '审批 · 分享 · 发布', en: 'Approval · share · publish', icon: Link2, match: (p) => /approval|share|publish/i.test(p) },
  { name: '助理与模型', en: 'Agents & models', icon: Bot, match: (p) => /agent|model|schema/i.test(p) },
  { name: '可观测', en: 'Observability', icon: BarChart3, match: (p) => /observ|metric/i.test(p) },
  { name: '基础设施', en: 'Infrastructure', icon: Settings2, match: () => true },
];

type FileRow = { path: string; rawPath: string; data: CoverageFile };

function groupFiles(snapshot: CoverageSnapshot): { group: Group; files: FileRow[] }[] {
  const rows: FileRow[] = Object.entries(snapshot.files).map(([rawPath, data]) => ({
    path: rawPath.replace(/\\/g, '/').replace(/^app\//, ''),
    rawPath,
    data,
  }));
  const claimed = new Set<string>();
  return GROUPS.map((group) => {
    const files = rows.filter((r) => !claimed.has(r.path) && group.match(r.path));
    files.forEach((f) => claimed.add(f.path));
    return { group, files };
  }).filter((g) => g.files.length > 0);
}

function pct(covered: number, missing: number): number {
  const total = covered + missing;
  return total === 0 ? 100 : Math.round((covered / total) * 100);
}

export default function RuntimeCoveragePage() {
  const { tr } = useI18n();
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState('');
  const [snapshot, setSnapshot] = useState<CoverageSnapshot | null>(null);
  const [enabled, setEnabled] = useState(true);
  const [query, setQuery] = useState('');
  const [expanded, setExpanded] = useState<Set<string>>(new Set([GROUPS[0].name]));
  const [detail, setDetail] = useState<CoverageFileDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [resetTarget, setResetTarget] = useState<string | null>(null);
  const [refreshedAt, setRefreshedAt] = useState<string>('');

  const load = useCallback(async () => {
    setLoading(true);
    setErr('');
    try {
      const res = await getRuntimeCoverage();
      if (!res.enabled) {
        setEnabled(false);
        setSnapshot(null);
      } else {
        setEnabled(true);
        setSnapshot(res.coverage);
        setRefreshedAt(new Date().toISOString());
      }
    } catch (e) {
      setErr(errorText(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const grouped = useMemo(() => (snapshot ? groupFiles(snapshot) : []), [snapshot]);
  const s = snapshot?.summary;

  useAssistantPage('运行时覆盖率', 'Runtime coverage', {
    '总覆盖率': s?.percent_covered_display ?? '—',
    '已覆盖行': s ? String(s.covered_lines) : '—',
    '未覆盖行': s ? String(s.missing_lines) : '—',
    状态: enabled ? tr('采集中', 'collecting') : tr('未启用', 'disabled'),
  });

  // 明细弹窗的请求序号：连续点击不同文件时只接受最后一次响应。
  const detailSeq = useRef(0);

  const openFile = useCallback(async (path: string) => {
    const current = ++detailSeq.current;
    setDetailLoading(true);
    setErr('');
    try {
      const detail = await getRuntimeCoverageFile(path);
      if (current !== detailSeq.current) return;
      setDetail(detail);
    } catch (e) {
      if (current !== detailSeq.current) return;
      setErr(errorText(e));
      setDetail(null);
    } finally {
      if (current === detailSeq.current) setDetailLoading(false);
    }
  }, []);

  const closeDetail = useCallback(() => {
    detailSeq.current += 1;
    setDetail(null);
  }, []);

  const confirmReset = useCallback(async () => {
    if (!resetTarget) return;
    const path = resetTarget;
    try {
      await resetRuntimeCoverageFile(path);
      await load();
      // 若代码仍在执行，清掉的历史会被实时采集立刻补回——这正是预期行为。
      await openFile(path);
      // 全部成功后再关弹窗：ConfirmDialog 的 onConfirm 会在 resolve 后自行 onClose。
      setResetTarget(null);
    } catch (e) {
      // 重新抛出交给 ConfirmDialog 在仍打开的弹窗内展示，失败不关闭让用户重试。
      throw e;
    }
  }, [resetTarget, load, openFile]);

  const toggle = (name: string) => setExpanded((prev) => {
    const next = new Set(prev);
    if (next.has(name)) next.delete(name); else next.add(name);
    return next;
  });

  return (
    <main className="anim-fade flex flex-1 flex-col overflow-hidden">
      <PageHeader
        title={tr('运行时覆盖率', 'Runtime coverage')}
        subtitle={tr(
          'slipcover 实时采集；仅在 coverage 启动模式下有数据，服务运行中随时刷新',
          'Live coverage via slipcover; data only in coverage-start mode, refresh anytime while running',
        )}
        actions={
          <RowAction icon={RefreshCw} iconClassName={loading ? 'animate-spin' : undefined} disabled={loading} onClick={() => void load()}>
            {tr('刷新', 'Refresh')}
          </RowAction>
        }
        extra={
          <SearchInput
            value={query}
            onChange={setQuery}
            placeholder={tr('搜索功能或文件…', 'Search group or file…')}
            ariaLabel={tr('搜索文件', 'Search files')}
          />
        }
      />
      <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-6 pb-6 pt-3">
        {err && <ErrorBanner>{err}</ErrorBanner>}

        {!enabled ? (
          <div className="flex items-center gap-2 rounded-lg border border-zinc-800/60 bg-zinc-900/40 px-4 py-3 text-[11.5px] text-zinc-500">
            <AlertTriangle size={13} aria-hidden />
            {tr(
              '当前未以 coverage 模式启动，运行时未采集覆盖率。请用 scripts/service.ps1 coverage-start backend 启动后重试。',
              'Coverage is not enabled. Start the backend with scripts/service.ps1 coverage-start backend and retry.',
            )}
          </div>
        ) : s ? (
          <>
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-5">
              <MetricCard icon={BarChart3} label={tr('总覆盖率', 'Coverage')} value={`${s.percent_covered_display}%`} tone="accent" bar={s.percent_covered} />
              <MetricCard icon={FileText} label={tr('已覆盖行', 'Covered lines')} value={s.covered_lines.toLocaleString()} tone="ok" />
              <MetricCard icon={FileText} label={tr('未覆盖行', 'Missing lines')} value={s.missing_lines.toLocaleString()} tone="danger" />
              <MetricCard icon={FileText} label={tr('文件数', 'Files')} value={String(Object.keys(snapshot!.files).length)} tone="info" />
              <MetricCard
                icon={RefreshCw}
                label={tr('最后更新', 'Last refresh')}
                value={refreshedAt ? fullDateTime(refreshedAt) : '—'}
                hint={tr('点刷新重新取样', 'click refresh to resample')}
                tone="warn"
              />
            </div>

            {grouped.map(({ group, files }) => {
              const q = query.trim().toLowerCase();
              const matched = q
                ? files.filter((f) =>
                    f.path.toLowerCase().includes(q)
                    || group.name.toLowerCase().includes(q)
                    || group.en.toLowerCase().includes(q),
                  )
                : files;
              if (matched.length === 0) return null;
              const covered = matched.reduce((n, f) => n + f.data.summary.covered_lines, 0);
              const missing = matched.reduce((n, f) => n + f.data.summary.missing_lines, 0);
              const open = expanded.has(group.name) || Boolean(query.trim());
              const Icon = group.icon;
              return (
                <div key={group.name} className="overflow-hidden rounded-xl border border-zinc-800/60 bg-zinc-900/40">
                  <button type="button" onClick={() => toggle(group.name)} className="flex w-full items-center gap-3 px-4 py-3 text-left hover:bg-zinc-800/40">
                    <span className="text-[10px] text-zinc-600">{open ? '▾' : '▸'}</span>
                    <Icon size={15} className="shrink-0 text-accent" aria-hidden />
                    <span className="min-w-0">
                      <span className="block text-[12.5px] font-semibold text-zinc-100">{tr(group.name, group.en)}</span>
                      <span className="block text-[10.5px] text-zinc-600">{matched.length} {tr('个文件', 'files')}</span>
                    </span>
                    <span className="mx-3 h-1.5 max-w-[360px] flex-1 overflow-hidden rounded-full bg-zinc-800">
                      <span className="block h-full rounded-full bg-accent/70" style={{ width: `${pct(covered, missing)}%` }} />
                    </span>
                    <span className="w-10 text-right text-[12px] font-semibold tabular-nums text-accent">{pct(covered, missing)}%</span>
                    <span className="w-24 text-right text-[10.5px] tabular-nums text-zinc-600">{covered} / {covered + missing}</span>
                  </button>
                  {open && (
                    <div className="border-t border-zinc-800/60">
                      {matched.map((f) => {
                        const fp = pct(f.data.summary.covered_lines, f.data.summary.missing_lines);
                        return (
                          <div
                            key={f.path}
                            className="flex w-full items-center gap-3 border-b border-zinc-800/40 px-4 py-2 pl-9 last:border-0 hover:bg-zinc-800/30"
                          >
                            <button
                              type="button"
                              onClick={() => void openFile(f.rawPath)}
                              className="flex min-w-0 flex-1 items-center gap-3 text-left"
                            >
                              <span className="min-w-0 flex-1 truncate text-[11.5px] text-zinc-300">{f.path}</span>
                              <span className="h-1 w-24 shrink-0 overflow-hidden rounded-full bg-zinc-800">
                                <span className="block h-full rounded-full bg-accent/60" style={{ width: `${fp}%` }} />
                              </span>
                              <span className="w-12 text-right text-[11px] tabular-nums text-zinc-500">{f.data.summary.covered_lines}</span>
                              <span className="w-12 text-right text-[11px] tabular-nums text-zinc-500">{f.data.summary.missing_lines}</span>
                              <span className="w-10 text-right text-[11px] tabular-nums text-accent">{fp}%</span>
                            </button>
                            <RowActionIcon
                              icon={RotateCcw}
                              label={tr('重新统计该文件', 'Recount this file')}
                              tone="danger"
                              onClick={() => setResetTarget(f.rawPath)}
                            />
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })}

            {detailLoading && <div className="text-[11.5px] text-zinc-500">{tr('加载明细…', 'Loading detail…')}</div>}
          </>
        ) : loading ? (
          <div className="text-[11.5px] text-zinc-500">{tr('加载中…', 'Loading…')}</div>
        ) : null}
      </div>

      <Modal
        open={detail !== null}
        onClose={closeDetail}
        title={tr('文件覆盖率明细', 'File coverage detail')}
        size="xl"
        resizable
      >
        {detail === null ? null : (
          <div className="space-y-3">
            <div className="flex items-center justify-between gap-3 text-[11.5px] text-zinc-500">
              <span className="min-w-0 truncate font-sans text-zinc-300">{detail.path}</span>
              <span className="shrink-0 tabular-nums">
                {detail.executed_lines.length} {tr('覆盖', 'covered')} / {detail.executed_lines.length + detail.missing_lines.length}
              </span>
              <span className="shrink-0 text-[10.5px]">
                <span className="text-ok">+ {tr('已覆盖', 'covered')}</span>
                {'  '}
                <span className="text-danger">- {tr('未覆盖', 'missing')}</span>
              </span>
            </div>
            <pre className="max-h-[60vh] overflow-auto rounded-lg border border-zinc-800/60 bg-zinc-950 px-3 py-2 font-sans text-[11px] leading-5 text-zinc-300">
              {[...new Set([...detail.executed_lines, ...detail.missing_lines])].sort((a, b) => a - b).map((n) => (
                <div key={n} className={detail.missing_lines.includes(n) ? 'bg-danger/[0.06]' : undefined}>
                  <span className={`inline-block w-4 text-center ${detail.missing_lines.includes(n) ? 'text-danger' : 'text-ok'}`}>
                    {detail.missing_lines.includes(n) ? '-' : '+'}
                  </span>
                  <span className="mr-2 inline-block w-9 text-right text-zinc-600 tabular-nums">{n}</span>
                  <span>{detail.source[String(n)] ?? ''}</span>
                </div>
              ))}
            </pre>
          </div>
        )}
      </Modal>

      <ConfirmDialog
        open={resetTarget !== null}
        title={tr('重新统计该文件', 'Recount this file')}
        description={tr(
          '将清除该文件的历史累计覆盖（当前进程已采集的行也会一并清除）。若代码仍在执行，清除后覆盖率会立即重新累积，这是正常行为。',
          'Clear this file’s accumulated coverage history (including lines already captured in this process). If the code is still running, coverage will immediately re-accumulate — this is expected.',
        )}
        confirmLabel={tr('重新统计', 'Recount')}
        danger
        onConfirm={() => confirmReset()}
        onClose={() => setResetTarget(null)}
      />
    </main>
  );
}
