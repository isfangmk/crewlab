/**
 * 运行轨迹账本的纯 reducer：单一收口 send 回调 / onLive 总线 / 权威快照三路输入。
 *
 * 为什么是纯函数：
 * - 去重（knownKeys）、首帧序号（msgStart）、时间轴序号（seq）全部放进显式 state，
 *   不再藏在 hook 的 ref 里，便于「同一帧重放两次」的幂等测试；
 * - 所有状态变更集中在一处，send 与 onLive 不再各写一份 record* 逻辑，
 *   从根源消除「实时帧 + 历史 seed 两套数据硬拼」导致的重复轮次 / 残留进行中。
 *
 * 不造假：耗时取后端 monotonic 的 elapsed_ms / stats，缺失留空；状态只在真实
 * 终态（done / error / abort / 历史已落库）收口，流入中一律 running。
 */
import type { ChatMessage } from '@/api/chat';
import type { ChatTurnAction } from '@/api/chat';
import { interpreterArtifactsOf } from '@/lib/artifactResult';
import { segmentBodyWithCharts } from '@/lib/chartAnchors';
import type { TrajectoryEvent } from './trajectoryTypes';

/** 相邻事件的合成时间轴步长（ms），仅作坐标，不是真实耗时。 */
const STEP_MS = 400;

export type LedgerState = {
  events: TrajectoryEvent[];
  seq: number;
  /** 每个消息段首帧的序号：delta 条宽从这里起算。 */
  msgStart: Record<string, number>;
  /** 唯一去重真相源：所有输入路径共用。 */
  knownKeys: Set<string>;
};

export function emptyLedger(): LedgerState {
  return { events: [], seq: 0, msgStart: {}, knownKeys: new Set() };
}

/** 真实发生时间：服务端时戳优先，否则取接收时刻。 */
function wall(serverTs?: string): number {
  if (serverTs) {
    const t = Date.parse(serverTs);
    if (!Number.isNaN(t)) return t;
  }
  return Date.now();
}

const nextTs = (s: LedgerState): number => s.seq++ * STEP_MS;

/**
 * 统一入账原语：key 已存在则 merge，否则新增并登记 key。
 * 去重与登记都在生成新 state 时同步完成，保持幂等。
 */
function upsert(
  s: LedgerState,
  e: TrajectoryEvent,
  merge?: (cur: TrajectoryEvent) => TrajectoryEvent,
): LedgerState {
  if (s.knownKeys.has(e.key)) {
    if (!merge) return s;
    const idx = s.events.findIndex((x) => x.key === e.key);
    if (idx < 0) return s;
    const events = s.events.slice();
    events[idx] = merge(events[idx]);
    return { ...s, events };
  }
  const knownKeys = new Set(s.knownKeys);
  knownKeys.add(e.key);
  return { ...s, events: [...s.events, e], knownKeys };
}

/** 流入中文本（思考/正文）终态收口：只改 running 的，历史 success 不误伤。 */
function finalizeText(s: LedgerState, status: 'success' | 'error'): LedgerState {
  return {
    ...s,
    events: s.events.map((e) =>
      (e.type === 'thinking' || e.type === 'assistant') && e.status === 'running'
        ? { ...e, status }
        : e,
    ),
  };
}

function ingestUser(s: LedgerState, e: Extract<ChatTurnAction, { kind: 'user' }>['event']): LedgerState {
  if (!e.message_id) return s;
  return upsert(s, {
    key: `user:${e.message_id}`, id: e.message_id, ts: nextTs(s), wallTime: wall(),
    type: 'user', text: e.content, messageId: e.message_id,
  }, (cur) => ({ ...cur, wallTime: wall() }));
}

function ingestDelta(
  s: LedgerState,
  e: Extract<ChatTurnAction, { kind: 'thinking_delta' | 'assistant_delta' }>['event'],
  type: 'thinking' | 'assistant',
): LedgerState {
  if (!e.message_id) return s;
  const key = `msg:${e.message_id}`;
  // 段结束帧（delta=""、final=true）：不追加文本，按段收口为 success，
  // 耗时定格在该帧 elapsed_ms。与 partial 同源登记 msgStart，终帧先到也能锚定时间轴。
  if (e.final === true && e.delta === '') {
    const ts = s.msgStart[key] ?? nextTs(s);
    return upsert(
      { ...s, msgStart: { ...s.msgStart, [key]: ts } },
      {
        key, id: e.message_id, ts, wallTime: wall(),
        type, status: 'success', durationMs: e.elapsed_ms, messageId: e.message_id,
      },
      (cur) => ({ ...cur, status: 'success', durationMs: e.elapsed_ms ?? cur.durationMs }),
    );
  }
  if (typeof e.delta !== 'string' || e.delta === '') return s;
  const ts = s.msgStart[key] ?? nextTs(s);
  const created: TrajectoryEvent = {
    key, id: e.message_id, ts, wallTime: wall(), type, status: 'running',
    durationMs: e.elapsed_ms, text: e.delta, messageId: e.message_id,
  };
  return upsert(
    { ...s, msgStart: { ...s.msgStart, [key]: ts } },
    created,
    (cur) => ({
      ...cur, type,
      // 已收口（status=success）的迟到 partial 只补文本：状态与时间轴、耗时都定格，
      // 直接从事件自身状态推断，无需额外的收口标记。
      status: cur.status === 'success' ? 'success' : 'running',
      durationMs: cur.status === 'success' ? cur.durationMs : (e.elapsed_ms ?? cur.durationMs),
      text: `${cur.text ?? ''}${e.delta}`,
      ts: cur.status === 'success' ? cur.ts : ts,
    }),
  );
}

function ingestToolStart(s: LedgerState, e: Extract<ChatTurnAction, { kind: 'tool_start' }>['event']): LedgerState {
  if (!e.tool_call_id) return s;
  return upsert(s, {
    key: `tool:${e.tool_call_id}`, id: e.tool_call_id, ts: nextTs(s), wallTime: wall(e.started_at),
    type: 'tool', status: 'running', toolCallId: e.tool_call_id, name: e.name, title: e.name,
    input: e.arguments ?? e.arguments_raw, startedAt: e.started_at,
  });
}

function ingestToolEnd(s: LedgerState, e: Extract<ChatTurnAction, { kind: 'tool_end' }>['event']): LedgerState {
  if (!e.tool_call_id) return s;
  const key = `tool:${e.tool_call_id}`;
  const patch: Partial<TrajectoryEvent> = {
    type: 'tool',
    status: e.status === 'error' || e.status === 'timeout' ? e.status
      : e.status === 'success' ? 'success' : 'running',
    name: e.name, title: e.name, output: e.result ?? e.result_raw,
    durationMs: e.duration_ms ?? 0, wallTime: wall(e.started_at), endedAt: e.ended_at,
  };
  // 仅在首次见到该 key 时分配 ts；重连回放走 merge 不推进序号，保持幂等。
  if (s.knownKeys.has(key)) {
    return upsert(s, { key, id: e.tool_call_id, ts: 0, ...patch } as TrajectoryEvent,
      (cur) => ({ ...cur, ...patch }));
  }
  return upsert(s, {
    key, id: e.tool_call_id, ts: nextTs(s), ...patch, toolCallId: e.tool_call_id,
    startedAt: e.started_at,
  } as TrajectoryEvent);
}

function ingestArtifact(s: LedgerState, e: Extract<ChatTurnAction, { kind: 'artifact_inline' }>['event']): LedgerState {
  // 用帧派生 key（tool_call_id + anchor）而非 seq：重放同一图表不重复入账。
  const key = `artifact:${e.tool_call_id}:${e.anchor}`;
  return upsert(s, {
    key, id: key, ts: nextTs(s), wallTime: wall(), type: 'artifact',
    title: e.artifact?.title ?? '图表',
  });
}

function ingestDone(s: LedgerState, a: Extract<ChatTurnAction, { kind: 'done' }>): LedgerState {
  const closed = finalizeText(s, 'success');
  const duration = a.reply?.duration_ms ?? undefined;
  const done: TrajectoryEvent = {
    key: 'done', id: 'done', ts: nextTs(closed),
    wallTime: wall(a.reply?.assistant_message?.created_at),
    type: 'done', status: 'success',
    text: duration != null ? `完成 · ${duration}ms` : '完成', durationMs: duration,
  };
  // 固定 key 天然幂等；merge 让 rebuild 先建的占位 done 行被 reply 权威值覆盖。
  return upsert(closed, done, (cur) => ({ ...done, ts: cur.ts }));
}

/**
 * 权威快照重建：done 帧 / getMessages 返回的同款 wire 列表，一次性重建整本账本。
 * 耗时/时戳全部从快照自身派生，不依赖调用方额外传参——快照是唯一真相源。
 */
export function rebuildLedger(messages: ChatMessage[]): LedgerState {
  let s = emptyLedger();
  let lastCreatedAt: string | undefined;
  // 第一遍：产出物按 tool_call_id 归集（对话气泡与轨迹账本共用 interpreterArtifactsOf 口径）。
  // 工具卡可能出现在正文前后，先收齐再按正文锚点配对，不依赖消息顺序。
  const artifactsByTool = new Map<string, ReturnType<typeof interpreterArtifactsOf>>();
  for (const m of messages) {
    if (m.kind !== 'tool_card' && m.role !== 'tool') continue;
    const callId = m.tool_call?.id || m.id;
    const arts = interpreterArtifactsOf(m.tool_call ?? {});
    if (arts.length > 0) artifactsByTool.set(callId, arts);
  }
  for (const m of messages) {
    if (m.created_at) lastCreatedAt = m.created_at;
    if (m.role === 'user' && m.id) {
      s = upsert(s, {
        key: `user:${m.id}`, id: m.id, ts: nextTs(s), wallTime: wall(m.created_at), type: 'user',
        text: m.content, messageId: m.id,
      });
      continue;
    }
    if (m.kind === 'tool_card' || m.role === 'tool') {
      const tc = m.tool_call;
      if (!tc) continue;
      const callId = tc.id || m.id;
      s = upsert(s, {
        key: `tool:${callId}`, id: callId, ts: nextTs(s), wallTime: wall(m.created_at), type: 'tool',
        name: tc.name, title: tc.name,
        status: tc.status === 'pending' ? 'pending' : tc.status,
        durationMs: tc.duration_ms ?? undefined,
        input: tc.arguments ?? tc.arguments_raw, output: tc.result ?? tc.result_raw,
        toolCallId: callId, startedAt: m.created_at,
      });
      continue;
    }
    if (m.role === 'assistant' && m.id && m.kind !== 'thinking') {
      const type = 'assistant';
      s = upsert(s, {
        key: `msg:${m.id}`, id: m.id, ts: nextTs(s), wallTime: wall(m.created_at), type,
        // 历史消息已落库、流入结束：显式 success。耗时从落库 stats 恢复，无数据留空不造假。
        status: 'success',
        durationMs: m.stats?.duration_ms,
        text: m.content, messageId: m.id,
      });
      // 正文里命中锚点的产出物补成 artifact 事件，与流式 artifact_inline 同 key 保持幂等，
      // 修复内联图表事件在 done 快照/refetch 重建后消失。
      for (const [callId, arts] of artifactsByTool) {
        for (const seg of segmentBodyWithCharts(m.content ?? '', arts)) {
          if (seg.type !== 'chart') continue;
          s = upsert(s, {
            key: `artifact:${callId}:${seg.anchor}`,
            id: `artifact:${callId}:${seg.anchor}`, ts: nextTs(s), wallTime: wall(m.created_at),
            type: 'artifact', title: seg.artifact.title ?? '图表',
          });
        }
      }
      continue;
    }
    if (m.role === 'assistant' && m.id) {
      // 思考段：与正文分开处理（正文分支已 continue）
      s = upsert(s, {
        key: `msg:${m.id}`, id: m.id, ts: nextTs(s), wallTime: wall(m.created_at), type: 'thinking',
        status: 'success', durationMs: m.stats?.thinking_duration_ms,
        text: m.content, messageId: m.id,
      });
    }
  }
  // 快照里没有 done 消息行：用末条消息时戳标记本轮完成时刻。
  // 时戳缺失时留空（不伪造 1970），耗时不在快照里则不显示——由实时 done 帧渲染。
  if (messages.length > 0) {
    s = upsert(s, {
      key: 'done', id: 'done', ts: nextTs(s),
      wallTime: lastCreatedAt ? Date.parse(lastCreatedAt) || undefined : undefined,
      type: 'done', status: 'success', text: '完成',
    });
  }
  return s;
}

/** 单一 ingest 入口：所有输入路径（send / onLive / 权威快照）都经此。 */
export function ingestLedger(s: LedgerState, action: ChatTurnAction): LedgerState {
  switch (action.kind) {
    case 'user': return ingestUser(s, action.event);
    case 'thinking_delta': return ingestDelta(s, action.event, 'thinking');
    case 'assistant_delta': return ingestDelta(s, action.event, 'assistant');
    case 'tool_start': return ingestToolStart(s, action.event);
    case 'tool_end': return ingestToolEnd(s, action.event);
    case 'artifact_inline': return ingestArtifact(s, action.event);
    case 'done': return ingestDone(s, action);
    case 'error':
    case 'abort': return finalizeText(s, action.kind === 'error' ? 'error' : 'success');
    // approval / 胶囊快照帧不改账本事件集（各自走独立投影），保留入口便于扩展。
    case 'approval_pending':
    case 'approval_done':
    case 'plan_updated':
    case 'collaboration_updated': return s;
  }
}
