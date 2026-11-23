// 统一任务图工作台：右栏按依赖拓扑展示一张图的所有节点，
// 点节点展开结论/证据/日志/工具轨迹；SSE 静默对齐 + loadSeq 竞态保护 + 定位高亮。

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronRight,
  CornerDownRight,
  GitBranch,
  RefreshCw,
  SkipForward,
  Wrench,
  X,
} from 'lucide-react';

import {
  getTaskGraphDetail,
  listTaskGraphs,
  retryGraphNode,
  skipGraphNode,
  subscribeGraphEvents,
  type GraphFinding,
  type TaskGraph,
  type TaskGraphNode,
  type TaskGraphStreamEvent,
} from '@/api/taskGraph';
import { CHAT_LIVE_EVENT, relaySummaryDelta, requestChatRefetch, type ChatLiveDetail } from '@/lib/chatLiveBus';
import { fmtDuration, useTicker } from '@/lib/runTimer';
import { fullDateTime } from '@/lib/format';
import { GRAPH_STATUS_META, NODE_STATUS_META } from '@/lib/taskGraphStatus';
import { buildMermaidGraph } from '@/lib/taskGraphMermaid';
import { MermaidGraph } from '@/components/MermaidGraph';
import { cn } from '@/lib/cn';
import {
  CodeBlock,
  EmptyState,
  RowAction,
  Select,
  StatusPill,
  flash,
} from '@/components/ui';
import { errorText } from '@/lib/errors';
import { useI18n } from '@/i18n/locale';

export type TaskGraphLocateTarget =
  | { kind: 'finding'; n: number }
  | { kind: 'node'; nodeUid: string };

// 节点实时过程条目：工具调用按 callId 聚合发起与返回，普通日志作为文本行。
type TextProcessEntry = { kind: 'text'; text: string; at: number };
type ToolProcessEntry = {
  kind: 'tool'; callId: string; tool: string; at: number;
  intent?: string; args?: unknown; response?: unknown; durationMs?: number;
};
type ProcessEntry = TextProcessEntry | ToolProcessEntry;

export function TaskGraphWorkbench({
  sessionId,
  locate,
  onClose,
}: {
  sessionId: string;
  locate?: (TaskGraphLocateTarget & { seq: number }) | null;
  onClose(): void;
}) {
  const { tr } = useI18n();
  const [items, setItems] = useState<TaskGraph[] | null>(null);
  const [selectedUid, setSelectedUid] = useState<string | null>(null);
  const [wire, setWire] = useState<TaskGraph | null>(null);
  const [err, setErr] = useState('');
  // 节点实时过程：工具调用按 call_id 聚合成条目（发起→返回），普通日志作为文本行。
  const [liveProcess, setLiveProcess] = useState<Record<string, ProcessEntry[]>>({});
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [highlightN, setHighlightN] = useState<number | null>(null);
  const [pendingLocate, setPendingLocate] = useState<TaskGraphLocateTarget | null>(null);
  // 聚焦节点：工作台整栏切到该节点的实时过程页，点返回回到拓扑列表。
  const [focusUid, setFocusUid] = useState<string | null>(null);
  const loadSeq = useRef(0);

  const active = (wire?.status ?? 'running') === 'running';
  const tick = useTicker(active);

  const loadList = useCallback(async () => {
    try {
      const res = await listTaskGraphs({ session_id: sessionId, limit: 20 });
      setItems(res.items);
      setSelectedUid((cur) => (cur && res.items.some((g) => g.graph_uid === cur) ? cur : res.items[0]?.graph_uid ?? null));
    } catch (e) {
      setErr(errorText(e));
    }
  }, [sessionId]);

  const loadWire = useCallback(async (uid: string, silent: boolean) => {
    const seq = (loadSeq.current += 1);
    if (!silent) setWire(null);
    try {
      const data = await getTaskGraphDetail(uid);
      if (seq !== loadSeq.current) return; // 过期快照不覆盖新的
      setWire(data);
      setErr('');
    } catch (e) {
      if (seq !== loadSeq.current) return;
      if (!silent) setErr(errorText(e));
    }
  }, []);

  const appendProcess = useCallback((nodeUid: string, entry: ProcessEntry) => {
    setLiveProcess((prev) => ({
      ...prev,
      [nodeUid]: [...(prev[nodeUid] ?? []), entry].slice(-200),
    }));
  }, []);

  // 工具返回补到同 callId 的调用条目上，保持"一次调用一条"的时间线口径。
  const appendToolResult = useCallback((nodeUid: string, callId: string, response: unknown, durationMs?: number) => {
    setLiveProcess((prev) => {
      const items = prev[nodeUid] ?? [];
      const idx = items.findIndex((e) => e.kind === 'tool' && e.callId === callId);
      if (idx < 0) return prev;
      const next = items.slice();
      next[idx] = { ...next[idx], response, durationMs } as ToolProcessEntry;
      return { ...prev, [nodeUid]: next };
    });
  }, []);

  useEffect(() => { void loadList(); }, [loadList]);

  // graph_created 切到新图；graph_updated 只刷新已打开的同一张图（对话改草稿后拓扑即时更新）。
  useEffect(() => {
    const onLive = (e: Event) => {
      const detail = (e as CustomEvent<ChatLiveDetail>).detail;
      if (detail?.type === 'graph_created' && detail.graphUid) {
        setSelectedUid(detail.graphUid);
        setFocusUid(null);
        void loadList();
      } else if (detail?.type === 'graph_updated' && detail.graphUid === selectedUid) {
        void loadWire(selectedUid, true);
      }
    };
    window.addEventListener(CHAT_LIVE_EVENT, onLive);
    return () => window.removeEventListener(CHAT_LIVE_EVENT, onLive);
  }, [loadList, loadWire, selectedUid]);

  useEffect(() => {
    if (selectedUid) void loadWire(selectedUid, false);
  }, [selectedUid, loadWire]);

  useEffect(() => {
    if (!selectedUid) return;
    const ctrl = new AbortController();
    subscribeGraphEvents(
      selectedUid,
      (ev: TaskGraphStreamEvent) => {
        if (ev.event === 'summary_delta') {
          relaySummaryDelta(ev.message_id, ev.delta, ev.partial);
          return;
        }
        if (ev.event === 'node_log') {
          // 工具调用/返回行由 node_tool 承载结构化数据，这里只留非工具的节点级文本行。
          if (ev.tool) return;
          appendProcess(ev.node_uid, { kind: 'text', text: ev.line, at: Date.now() / 1000 });
          return;
        }
        if (ev.event === 'node_tool') {
          if (ev.phase === 'tool_call') {
            appendProcess(ev.node_uid, {
              kind: 'tool', callId: ev.call_id, tool: ev.tool,
              intent: ev.intent, args: ev.args, at: ev.at,
            });
          } else {
            appendToolResult(ev.node_uid, ev.call_id, ev.response, ev.duration_ms);
          }
          return;
        }
        if (ev.event === 'graph_finished' && ev.summary_message_id) {
          requestChatRefetch();
        }
        void loadWire(selectedUid, true); // 静默对齐 DB，不闪空
      },
      ctrl.signal,
    ).catch((e) => {
      if ((e as Error).name !== 'AbortError') setErr(errorText(e));
    });
    return () => ctrl.abort();
  }, [selectedUid, loadWire, appendProcess, appendToolResult]);

  // 定位：从引用角标/折叠块跳到具体节点或发现。
  useEffect(() => {
    if (!locate) return;
    setPendingLocate(locate);
    if (locate.kind === 'node') setFocusUid(locate.nodeUid);
  }, [locate]);

  useEffect(() => {
    if (!pendingLocate || !items) return;
    let owner: TaskGraph | undefined;
    if (pendingLocate.kind === 'node') {
      owner = items.find((g) => g.nodes.some((n) => n.node_uid === pendingLocate.nodeUid));
    } else {
      owner = items.find((g) => g.nodes.some((n) => n.findings.some((f, i) => i + 1 === pendingLocate.n)));
    }
    if (!owner) return;
    if (owner.graph_uid !== selectedUid) {
      setSelectedUid(owner.graph_uid);
      return; // 等新图的 wire 加载完再滚
    }
    if (!wire) return;
    if (pendingLocate.kind === 'node') {
      setFocusUid(pendingLocate.nodeUid);
    } else {
      setHighlightN(pendingLocate.n);
      const node = wire.nodes.find((n) => n.findings.some((_f, i) => i + 1 === pendingLocate.n));
      if (node) {
        setFocusUid(node.node_uid);
        requestAnimationFrame(() => requestAnimationFrame(() => {
          document.getElementById(`tg-finding-${node.node_uid}-${pendingLocate.n}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' });
        }));
      }
    }
    setPendingLocate(null);
  }, [pendingLocate, items, selectedUid, wire]);

  const stats = wire?.stats;
  const callbackName = useMemo(
    () => `tg_wb_click_${(selectedUid ?? 'none').replace(/[^a-zA-Z0-9_]/g, '_')}`,
    [selectedUid],
  );
  const mermaidText = useMemo(
    () => buildMermaidGraph(wire?.nodes ?? [], callbackName),
    [wire, callbackName],
  );
  const meta = wire ? GRAPH_STATUS_META[wire.status] : GRAPH_STATUS_META.running;

  const doRetry = async (nodeUid: string) => {
    if (!selectedUid) return;
    setBusyKey(nodeUid);
    try {
      await retryGraphNode(selectedUid, nodeUid);
      flash('ok', tr('已重试节点', 'Node retried'));
      await loadWire(selectedUid, true);
    } catch (e) {
      flash('err', errorText(e));
    } finally {
      setBusyKey(null);
    }
  };

  const doSkip = async (nodeUid: string) => {
    if (!selectedUid) return;
    setBusyKey(nodeUid);
    try {
      await skipGraphNode(selectedUid, nodeUid);
      flash('ok', tr('已跳过节点', 'Node skipped'));
      await loadWire(selectedUid, true);
    } catch (e) {
      flash('err', errorText(e));
    } finally {
      setBusyKey(null);
    }
  };

  return (
    <aside
      className="flex h-full w-[26rem] shrink-0 flex-col overflow-hidden border-l border-zinc-800/60 bg-zinc-900/40"
      aria-label={tr('任务图工作台', 'Task graph workbench')}
    >
      <div className="border-b border-zinc-800/60 px-4 py-3">
        <div className="flex items-center gap-2">
          <span className="grid h-6 w-6 shrink-0 place-items-center rounded-lg bg-accent/12 text-accent">
            <GitBranch size={14} />
          </span>
          <span className="text-[10px] font-semibold tracking-[0.08em] text-accent">
            {tr('任务图 · 拓扑', 'TASK GRAPH · TOPOLOGY')}
          </span>
          {wire && <span className="text-[10px] text-zinc-600">#{wire.id}</span>}
          {wire && <StatusPill tone={meta.tone} label={tr(meta.zh, meta.en)} pulse={meta.pulse} />}
          <button type="button" onClick={onClose} aria-label={tr('关闭', 'Close')} className="ml-auto text-zinc-500 hover:text-zinc-200">
            <X size={15} />
          </button>
        </div>
        {wire && !focusUid && (
          <>
            <div className="mt-2 line-clamp-2 text-[14px] font-semibold text-zinc-100">
              {wire.title || wire.question}
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[10px] text-zinc-500">
              <span>{tr('开始于', 'Started')} {wire.started_at || wire.created_at ? fullDateTime(wire.started_at ?? wire.created_at ?? '') : '—'}</span>
              <span>{tr('全程', 'Total')} {fmtDuration(wire.duration_ms || (active && wire.started_at ? tick - new Date(wire.started_at).getTime() : 0))}</span>
              <span>{stats?.running ?? 0} {tr('个节点在跑', 'nodes running')}</span>
            </div>
            {/* 拓扑图：mermaid 按 depends_on 渲染并行起点与汇合，节点按状态着色 */}
            <div className="mt-3 rounded-lg border border-zinc-800/60 bg-zinc-950/40 px-2 py-2">
              {wire && wire.nodes.length > 0 && (
                <MermaidGraph
                  definition={mermaidText}
                  ariaLabel={tr('任务图拓扑：点击节点查看详情', 'Task graph topology: click a node for details')}
                  className="[&_svg]:max-h-44 [&_.node]:cursor-pointer"
                  callbackName={callbackName}
                  onNodeClick={(uid) => setFocusUid(uid)}
                />
              )}
            </div>
            {items && items.length > 1 && (
              <div className="mt-3">
                <Select
                  value={selectedUid ?? ''}
                  onValueChange={(v) => { setFocusUid(null); setSelectedUid(v); }}
                  options={items.map((g) => ({ value: g.graph_uid, label: g.title || g.question || g.graph_uid.slice(0, 8) }))}
                  aria-label={tr('切换任务图', 'Switch task graph')}
                />
              </div>
            )}
          </>
        )}
      </div>

      {err && <div className="border-b border-danger/20 bg-danger/5 px-4 py-2 text-[11px] text-danger">{err}</div>}

      {focusUid && wire ? (
        (() => {
          const node = wire.nodes.find((n) => n.node_uid === focusUid);
          if (!node) return null;
          const nm = NODE_STATUS_META[node.status] ?? NODE_STATUS_META.pending;
          const canRecover = node.status === 'failed' || node.status === 'stopped';
          return (
            <div className="flex min-h-0 flex-1 flex-col">
              <div className="flex items-center gap-2 border-b border-zinc-800/60 px-3 py-2">
                <button
                  type="button"
                  onClick={() => setFocusUid(null)}
                  className="flex items-center gap-1 text-[11px] text-zinc-400 hover:text-zinc-100"
                >
                  <ChevronRight size={13} className="rotate-180" />
                  {tr('返回节点列表', 'Back to nodes')}
                </button>
                <span className="ml-auto"><StatusPill tone={nm.tone} label={tr(nm.zh, nm.en)} pulse={nm.pulse} /></span>
              </div>
              <div className="flex-1 overflow-y-auto px-4 py-3">
                <div className="text-[15px] font-semibold text-zinc-100">{node.name}</div>
                <div className="mt-0.5 text-[10px] text-zinc-500">
                  {node.local_id} · {tr('第', 'Step')} {node.order_index + 1}
                  {node.attempt > 1 && ` · #${node.attempt}`}
                </div>
                {node.target && (
                  <div className="mt-2 rounded-lg border border-zinc-800/60 bg-zinc-950/40 px-2.5 py-2 text-[11px] leading-relaxed text-zinc-300">
                    {node.target}
                  </div>
                )}
                <div className="mt-4">
                  <NodeProcessTimeline entries={liveProcess[node.node_uid] ?? []} />
                </div>
                {node.summary && (
                  <div className="mt-3">
                    <div className="mb-1 text-[10px] text-zinc-500">{tr('结论', 'Conclusion')}</div>
                    <div className="whitespace-pre-wrap text-[11px] leading-relaxed text-zinc-300">{node.summary}</div>
                  </div>
                )}
                {node.findings.map((f, i) => (
                  <div key={i} className="mt-2">
                    <FindingRow finding={f} n={i + 1} highlighted={highlightN === i + 1} anchorId={`tg-finding-${node.node_uid}-${i + 1}`} />
                  </div>
                ))}
                {node.error && (
                  <div className="mt-2 flex items-start gap-1.5 rounded-md border border-danger/20 bg-danger/5 px-2 py-1.5 text-[10.5px] text-danger">
                    <AlertTriangle size={12} className="mt-0.5 shrink-0" /> {node.error}
                  </div>
                )}
                {canRecover && (
                  <div className="mt-4 flex items-center gap-2 border-t border-zinc-800/60 pt-3">
                    <RowAction icon={RefreshCw} tone="positive" onClick={() => void doRetry(node.node_uid)} disabled={busyKey === node.node_uid}>
                      {busyKey === node.node_uid ? tr('处理中…', 'Working…') : tr('重试此节点', 'Retry node')}
                    </RowAction>
                    <RowAction icon={SkipForward} onClick={() => void doSkip(node.node_uid)} disabled={busyKey === node.node_uid}>
                      {tr('跳过并继续', 'Skip & continue')}
                    </RowAction>
                  </div>
                )}
              </div>
            </div>
          );
        })()
      ) : items !== null && items.length === 0 ? (
        <EmptyState icon={GitBranch} title={tr('本会话还没有任务图', 'No task graph in this session')} hint={tr('提交任务图后，进度会实时出现在这里', 'Progress appears here after you submit a graph')} />
      ) : !wire ? (
        <div className="flex h-40 items-center justify-center text-[12px] text-zinc-600">{tr('加载中…', 'Loading…')}</div>
      ) : (
        <>
          <div className="grid grid-cols-3 gap-2 border-b border-zinc-800/60 px-4 py-3">
            <StatCell label={tr('进度', 'Progress')} value={`${(stats?.succeeded ?? 0) + (stats?.skipped ?? 0)}/${stats?.total ?? 0}`} />
            <StatCell label={tr('工具调用', 'Tool calls')} value={String(stats?.tool_calls ?? 0)} />
            <StatCell label={tr('用量', 'Usage')} value={wire.used_tokens > 0 ? `${(wire.used_tokens / 1000).toFixed(1)}k` : '—'} unit="tok" />
          </div>
          <div className="flex-1 overflow-y-auto px-3 py-3">
            <div className="flex flex-col gap-1.5">
              {wire.nodes.map((node) => (
                <NodeRow
                  key={node.node_uid}
                  node={node}
                  process={liveProcess[node.node_uid] ?? []}
                  onFocus={() => setFocusUid(node.node_uid)}
                  tick={tick}
                />
              ))}
            </div>
          </div>
        </>
      )}
    </aside>
  );
}

function StatCell({ label, value, unit }: { label: string; value: string; unit?: string }) {
  return (
    <div className="rounded-lg border border-zinc-800/60 bg-zinc-950/40 px-2.5 py-2">
      <div className="text-[9.5px] tracking-wide text-zinc-500">{label}</div>
      <div className="mt-0.5 text-[15px] font-semibold tabular-nums text-zinc-100">
        {value}{unit && <span className="ml-0.5 text-[9px] font-normal text-zinc-500">{unit}</span>}
      </div>
    </div>
  );
}

function NodeRow({
  node, process, onFocus, tick,
}: {
  node: TaskGraphNode;
  process: ProcessEntry[];
  onFocus(): void;
  tick: number;
}) {
  const { tr } = useI18n();
  const nm = NODE_STATUS_META[node.status] ?? NODE_STATUS_META.pending;
  const elapsed = node.duration_ms > 0
    ? node.duration_ms
    : node.started_at && node.status === 'running'
      ? tick - new Date(node.started_at).getTime()
      : 0;
  const lastTool = [...process].reverse().find((e) => e.kind === 'tool') as ToolProcessEntry | undefined;

  return (
    <button
      type="button"
      onClick={onFocus}
      aria-label={tr(`查看 ${node.name} 的实时过程`, `View live process of ${node.name}`)}
      className={cn(
        'w-full overflow-hidden rounded-lg border text-left transition-colors hover:border-accent/40',
        node.status === 'running' ? 'border-accent/30 bg-accent/5'
          : node.status === 'failed' ? 'border-danger/30 bg-danger/5'
          : 'border-zinc-800/60 bg-zinc-950/40',
      )}
    >
      <div className="flex items-center gap-2 px-2.5 py-2">
        <span className={cn(
          'grid h-6 w-6 shrink-0 place-items-center rounded-md text-[10px] font-bold',
          node.status === 'succeeded' ? 'bg-ok/15 text-ok'
            : node.status === 'failed' ? 'bg-danger/15 text-danger'
            : node.status === 'skipped' ? 'bg-warn/15 text-warn'
            : 'bg-zinc-800 text-zinc-400',
        )}>
          {node.status === 'succeeded' ? <Check size={13} />
            : node.status === 'failed' ? <X size={13} />
            : node.status === 'skipped' ? <SkipForward size={12} />
            : node.order_index + 1}
        </span>
        <span className="min-w-0 flex-1">
          <span className="flex items-center gap-1.5">
            <span className="truncate text-[12px] font-medium text-zinc-100">{node.name}</span>
            {node.attempt > 1 && <span className="rounded bg-zinc-800 px-1 text-[9px] text-zinc-400">#{node.attempt}</span>}
          </span>
          <span className="block truncate text-[9.5px] text-zinc-600">
            {lastTool
              ? `${lastTool.tool}${lastTool.durationMs !== undefined ? ` · ${fmtDuration(lastTool.durationMs)}` : ''}`
              : node.depends_on.length > 0
                ? `${tr('依赖', 'depends on')} ${node.depends_on.join(', ')}`
                : node.local_id}
          </span>
        </span>
        {node.status !== 'running' && <StatusPill tone={nm.tone} label={tr(nm.zh, nm.en)} />}
        <span className="w-14 shrink-0 text-right text-[10px] tabular-nums text-zinc-500">
          {elapsed > 0 ? fmtDuration(elapsed) : node.status === 'pending' || node.status === 'queued' ? tr('排队中', 'Queued') : ''}
        </span>
        <ChevronRight size={13} className="shrink-0 text-zinc-500" />
      </div>
      {node.status === 'running' && (
        <div className="mx-2.5 mb-2 h-0.5 overflow-hidden rounded-full bg-zinc-800">
          <div className="h-full w-2/3 animate-pulse-dot rounded-full bg-accent/50" />
        </div>
      )}
    </button>
  );
}

// 节点实时过程：一次工具调用一条，展开看参数/意图/返回；文本行是节点级说明。
function NodeProcessTimeline({ entries }: { entries: ProcessEntry[] }) {
  const { tr } = useI18n();
  return (
    <div className="flex flex-col gap-1.5 rounded-lg border border-zinc-800/60 bg-zinc-950/30 px-2 py-2">
      <div className="text-[9.5px] font-semibold tracking-wide text-zinc-500">
        {tr('实时过程', 'LIVE PROCESS')}
      </div>
      {entries.map((entry, i) => entry.kind === 'text' ? (
        <div key={`t-${i}`} className="flex items-start gap-1.5 text-[10.5px] text-zinc-500">
          <span className="mt-[5px] h-1 w-1 shrink-0 rounded-full bg-zinc-600" />
          <span>{entry.text}</span>
        </div>
      ) : (
        <ToolProcessCard key={entry.callId} entry={entry} />
      ))}
    </div>
  );
}

function ToolProcessCard({ entry }: { entry: ToolProcessEntry }) {
  const { tr } = useI18n();
  const [showDetail, setShowDetail] = useState(false);
  const done = entry.response !== undefined;
  return (
    <div className={cn(
      'rounded-md border px-2 py-1.5',
      done ? 'border-zinc-800/60' : 'border-accent/30 bg-accent/5',
    )}>
      <button
        type="button"
        onClick={() => setShowDetail((v) => !v)}
        className="flex w-full items-center gap-1.5 text-left"
      >
        <span className={cn(
          'grid h-5 w-5 shrink-0 place-items-center rounded',
          done ? 'bg-zinc-800 text-zinc-400' : 'bg-accent/15 text-accent',
        )}>
          <Wrench size={11} />
        </span>
        <span className="min-w-0 flex-1 truncate text-[11px] font-medium text-zinc-200">{entry.tool}</span>
        {entry.durationMs !== undefined && (
          <span className="shrink-0 text-[9.5px] tabular-nums text-zinc-500">{fmtDuration(entry.durationMs)}</span>
        )}
        {!done && <span className="h-1 w-1 shrink-0 animate-pulse-dot rounded-full bg-accent" />}
        {done && <Check size={11} className="shrink-0 text-ok" />}
        {showDetail ? <ChevronDown size={12} className="text-zinc-500" /> : <ChevronRight size={12} className="text-zinc-500" />}
      </button>
      {entry.intent && (
        <div className="mt-1 flex items-start gap-1 pl-6 text-[10px] leading-relaxed text-zinc-400">
          <CornerDownRight size={11} className="mt-0.5 shrink-0 text-info" />
          <span className="text-info/90">{tr('为什么调用', 'Why')}：</span>
          <span className="min-w-0 flex-1">{entry.intent}</span>
        </div>
      )}
      {showDetail && (
        <div className="mt-1.5 flex flex-col gap-1.5 pl-6">
          {entry.args !== undefined && (
            <div>
              <div className="mb-0.5 text-[9.5px] text-zinc-500">{tr('调用参数', 'Arguments')}</div>
              <CodeBlock maxHeightClassName="max-h-32">{formatProcessValue(entry.args)}</CodeBlock>
            </div>
          )}
          {entry.response !== undefined && (
            <div>
              <div className="mb-0.5 text-[9.5px] text-zinc-500">{tr('返回结果', 'Result')}</div>
              <CodeBlock maxHeightClassName="max-h-32">{formatProcessValue(entry.response)}</CodeBlock>
            </div>
          )}
          {!done && <div className="text-[10px] text-zinc-500">{tr('等待工具返回…', 'Awaiting result…')}</div>}
        </div>
      )}
    </div>
  );
}

function formatProcessValue(value: unknown): string {
  if (value === undefined) return '';
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function FindingRow({ finding, n, highlighted, anchorId }: {
  finding: GraphFinding; n: number; highlighted: boolean; anchorId: string;
}) {
  const { tr } = useI18n();
  return (
    <div id={anchorId} className={cn('rounded-md border px-2 py-1.5', highlighted ? 'border-info/40 bg-info/10' : 'border-zinc-800/60')}>
      <div className="flex items-start gap-1.5">
        <span className="mt-0.5 inline-flex h-4 min-w-4 shrink-0 items-center justify-center rounded bg-info/15 px-1 text-[9px] font-semibold text-info">[{n}]</span>
        <span className="min-w-0 flex-1">
          <span className="block text-[11px] font-medium text-zinc-200">{finding.title}</span>
          {finding.detail && <span className="block text-[10.5px] leading-relaxed text-zinc-400">{finding.detail}</span>}
        </span>
      </div>
      {finding.evidence.length > 0 && (
        <div className="mt-1 flex flex-col gap-0.5 pl-6">
          {finding.evidence.slice(0, 3).map((ev, i) => (
            <div key={i} className="truncate text-[9.5px] text-zinc-600">
              {tr('证据', 'evidence')} {ev.call_id.slice(0, 8)} · {ev.tool} · {ev.excerpt.slice(0, 60)}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
