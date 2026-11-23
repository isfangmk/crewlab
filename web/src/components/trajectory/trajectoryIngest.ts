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
import type { TrajectoryEvent } from './trajectoryTypes';

/** 相邻事件的合成时间轴步长（ms），仅作坐标，不是真实耗时。 */
const STEP_MS = 400;

export type LedgerState = {
  events: TrajectoryEvent[];
  seq: number;
  /** 每个消息段首帧的序号：delta 条宽从这里起算。 */
  msgStart: Record<string, number>;
  /** 已收口的段 key：段结束单调不可逆，迟到的 partial 不得把 success 改回 running。 */
  finalizedKeys: Set<string>;
  /** 唯一去重真相源：所有输入路径共用。 */
  knownKeys: Set<string>;
};

export function emptyLedger(): LedgerState {
  return { events: [], seq: 0, msgStart: {}, finalizedKeys: new Set(), knownKeys: new Set() };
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

/** 流入中文本（思考/正文）终态收口：只改 running 的，历史 success 不误伤。
 * 同时把所有文本段登记为已收口，回合终结后迟到的 partial 不得再改状态。 */
function finalizeText(s: LedgerState, status: 'success' | 'error'): LedgerState {
  const finalizedKeys = new Set(s.finalizedKeys);
  for (const e of s.events) {
    if (e.type === 'thinking' || e.type === 'assistant') finalizedKeys.add(e.key);
  }
  return {
    ...s,
    finalizedKeys,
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
  // 耗时定格在该帧 elapsed_ms。登记 finalizedKeys 使收口单调不可逆——
  // SSE 重连/跨标签回放可能送来迟到的 partial，不得把已收口段改回 running。
  if (e.final === true && e.delta === '') {
    // 与 partial 同源登记 msgStart：终帧先到（重放场景）也能锚定同一时间轴位置。
    const ts = s.msgStart[key] ?? nextTs(s);
    const msgStart = { ...s.msgStart, [key]: ts };
    const finalizedKeys = new Set(s.finalizedKeys);
    finalizedKeys.add(key);
    return upsert(
      { ...s, msgStart, finalizedKeys },
      {
        key, id: e.message_id, ts, wallTime: wall(),
        type, status: 'success', durationMs: e.elapsed_ms, messageId: e.message_id,
      },
      (cur) => ({
        ...cur,
        status: 'success',
        durationMs: e.elapsed_ms ?? cur.durationMs,
      }),
    );
  }
  if (typeof e.delta !== 'string' || e.delta === '') return s;
  const ts = s.msgStart[key] ?? nextTs(s);
  const msgStart = { ...s.msgStart, [key]: ts };
  // 已收口段收到迟到 partial：只补文本/刷新耗时，保持 success 与已锚定的 ts 不变。
  const finalized = s.finalizedKeys.has(key);
  const created: TrajectoryEvent = {
    key, id: e.message_id, ts, wallTime: wall(), type,
    status: finalized ? 'success' : 'running',
    durationMs: e.elapsed_ms, text: e.delta, messageId: e.message_id,
  };
  return upsert(
    { ...s, msgStart },
    created,
    (cur) => ({
      ...cur,
      type,
      status: finalized ? 'success' : 'running',
      // 已收口段的耗时定格，不被迟到 partial 的更小 elapsed_ms 覆盖。
      durationMs: finalized ? cur.durationMs : (e.elapsed_ms ?? cur.durationMs),
      text: `${cur.text ?? ''}${e.delta}`,
      ts: finalized ? cur.ts : ts,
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
    title: e.artifact?.title ?? '图表', text: '图表已内联到正文',
  });
}

function ingestDone(s: LedgerState, a: Extract<ChatTurnAction, { kind: 'done' }>): LedgerState {
  const closed = finalizeText(s, 'success');
  const duration = a.reply?.duration_ms ?? undefined;
  // 单个回合只有一个 done 帧：用固定 key 天然幂等，重连重放不新增。
  return upsert(closed, {
    key: 'done', id: 'done', ts: nextTs(closed),
    wallTime: wall(a.reply?.assistant_message?.created_at),
    type: 'done', status: 'success',
    text: duration != null ? `完成 · ${duration}ms` : '完成', durationMs: duration,
  });
}

/** done 行的权威信息：只能来自 done 帧 reply，快照 messages 里没有这一行。 */
export type DoneInfo = { durationMs?: number; wallTime?: number };

/** 从 done reply 派生 done 行信息；时戳取快照末条消息（done 帧 created_at 为空壳）。 */
export function doneInfoFromReply(
  reply: { duration_ms?: number | null; messages?: ChatMessage[] } | null | undefined,
): DoneInfo | undefined {
  if (!reply) return undefined;
  const found = [...(reply.messages ?? [])].reverse().find((m) => m.created_at);
  const wallTime = found?.created_at ? Date.parse(found.created_at) : undefined;
  return {
    durationMs: reply.duration_ms ?? undefined,
    wallTime: wallTime != null && !Number.isNaN(wallTime) ? wallTime : undefined,
  };
}

/**
 * 权威快照重建：done 帧 / getMessages 返回的同款 wire 列表，一次性重建整本账本。
 * doneInfo 由调用方从 done 帧 reply 传入；无 reply 的纯 refetch 由 hook 层继承
 * 当前账本已有的 done 行信息，rebuild 自身绝不伪造缺失的耗时/时戳。
 */
export function rebuildLedger(messages: ChatMessage[], doneInfo?: DoneInfo): LedgerState {
  let s = emptyLedger();
  for (const m of messages) {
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
    if (m.role === 'assistant' && m.id) {
      const type = m.kind === 'thinking' ? 'thinking' : 'assistant';
      // 快照里的消息均已落库、流入结束：显式 success 并登记单调收口，
      // 迟到的实时 partial 重放不得把它们改回 running。
      const key = `msg:${m.id}`;
      s = {
        ...s,
        finalizedKeys: new Set(s.finalizedKeys).add(key),
      };
      s = upsert(s, {
        key, id: m.id, ts: nextTs(s), wallTime: wall(m.created_at), type,
        status: 'success',
        // 耗时从落库 stats 恢复（刷新后仍有值）；思考与正文各取对应字段，无数据留空不造假。
        durationMs: type === 'thinking'
          ? m.stats?.thinking_duration_ms
          : m.stats?.duration_ms,
        text: m.content, messageId: m.id,
      });
    }
  }
  // 快照里没有 done 消息行：done 行由调用方传入的 reply 信息重建，
  // 与实时 ingestDone 的 wallTime/duration 完全同源，避免「完成」丢耗时/回到 1970。
  if (messages.length > 0) {
    s = upsert(s, {
      key: 'done', id: 'done', ts: nextTs(s),
      wallTime: doneInfo?.wallTime ?? undefined,
      type: 'done', status: 'success',
      text: doneInfo?.durationMs != null ? `完成 · ${doneInfo.durationMs}ms` : '完成',
      durationMs: doneInfo?.durationMs,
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
    // approval 帧不改账本事件集（审批卡是消息列表投影），保留入口便于后续扩展。
    case 'approval_pending':
    case 'approval_done': return s;
  }
}
