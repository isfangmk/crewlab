/**
 * 运行轨迹记录器：把三路事件源（send 回调 / onLive 总线 / 历史消息）归一进一份账本。
 *
 * 设计要点：
 * - 用递增序号当时间轴坐标（而非墙钟），旧会话与新回合混排也能均匀铺开；
 * - delta 按 messageId 合并、工具按 call_id 合并，靠 key 去重，避免重连回放重复；
 * - 所有序号分配都在 setState 更新函数之外，避免 StrictMode 双调用导致时间戳跳变；
 * - 去重真相源只有一份 knownKeysRef：实时流与历史 seed 共用，否则同一轮会被记两遍
 *   （本标签页发消息：实时记一轮，随后 refetch 的 seed 因看不到实时 key 又记一轮）。
 */
import { useCallback, useRef, useState } from 'react';
import type { ChatMessage } from '@/api/chat';
import type {
  ArtifactInlineStreamEvent,
  AssistantDeltaStreamEvent,
  PostMessageResponse,
  ToolStreamEvent,
  UserMessageStreamEvent,
} from '@/api/chat';
import type { TrajectoryEvent } from './trajectoryTypes';

/** 相邻事件的合成时间间隔（ms），仅作时间轴坐标，不是真实耗时。 */
const STEP_MS = 400;

export function useTrajectoryRecorder() {
  const [events, setEvents] = useState<TrajectoryEvent[]>([]);
  const seqRef = useRef(0);
  // thinking/assistant delta 的起始序号：用于累计条宽。
  const msgStartRef = useRef<Record<string, number>>({});
  // 去重唯一真相源：实时流与历史 seed 共用，保证同一 key 只入账一次。
  const knownKeysRef = useRef<Set<string>>(new Set());

  const nextTs = useCallback(() => seqRef.current++ * STEP_MS, []);

  /** 真实发生时间：服务端有时戳取服务端，否则取浏览器接收时刻。 */
  const wall = (serverTs?: string): number => {
    if (serverTs) {
      const t = Date.parse(serverTs);
      if (!Number.isNaN(t)) return t;
    }
    return Date.now();
  };

  const reset = useCallback(() => {
    seqRef.current = 0;
    msgStartRef.current = {};
    knownKeysRef.current = new Set();
    setEvents([]);
  }, []);

  /**
   * 统一入账：key 已存在则按 merge 合并，否则新增并登记 key。
   * 去重与登记都在 setState 外同步完成，避免实时流与 seed 两路写入竞态导致重复。
   */
  const upsert = useCallback((e: TrajectoryEvent, merge?: (cur: TrajectoryEvent) => TrajectoryEvent) => {
    const known = knownKeysRef.current;
    if (known.has(e.key)) {
      if (merge) setEvents((prev) => {
        const idx = prev.findIndex((x) => x.key === e.key);
        if (idx < 0) return prev;
        const next = prev.slice();
        next[idx] = merge(next[idx]);
        return next;
      });
      return;
    }
    known.add(e.key);
    setEvents((prev) => [...prev, e]);
  }, []);

  const recordUser = useCallback(
    (e: UserMessageStreamEvent) => {
      if (!e.message_id) return;
      upsert({
        key: `user:${e.message_id}`,
        id: e.message_id,
        ts: nextTs(),
        wallTime: wall(),
        type: 'user',
        text: e.content,
        messageId: e.message_id,
      });
    },
    [upsert, nextTs],
  );

  const recordDelta = useCallback(
    (e: AssistantDeltaStreamEvent, type: 'thinking' | 'assistant') => {
      if (!e.message_id || typeof e.delta !== 'string') return;
      const key = `msg:${e.message_id}`;
      const ts = nextTs();
      const start = msgStartRef.current[key] ?? ts;
      msgStartRef.current[key] = start;
      upsert(
        {
          key,
          id: e.message_id,
          ts: start,
          wallTime: wall(),
          type,
          status: 'running',
          durationMs: e.elapsed_ms,
          text: e.delta,
          messageId: e.message_id,
        },
        (cur) => ({
          ...cur,
          type,
          // 流入中：状态进行中；耗时取后端最新 elapsed_ms（首帧为 0）。
          status: 'running',
          durationMs: e.elapsed_ms ?? cur.durationMs,
          text: `${cur.text ?? ''}${e.delta}`,
          ts: start,
        }),
      );
    },
    [upsert, nextTs],
  );

  const recordToolStart = useCallback(
    (e: ToolStreamEvent) => {
      if (!e.tool_call_id) return;
      upsert({
        key: `tool:${e.tool_call_id}`,
        id: e.tool_call_id,
        ts: nextTs(),
        wallTime: wall(e.started_at),
        type: 'tool',
        status: 'running',
        toolCallId: e.tool_call_id,
        name: e.name,
        title: e.name,
        input: e.arguments ?? e.arguments_raw,
        startedAt: e.started_at,
      });
    },
    [upsert, nextTs],
  );

  const recordToolEnd = useCallback(
    (e: ToolStreamEvent) => {
      if (!e.tool_call_id) return;
      const key = `tool:${e.tool_call_id}`;
      const durationMs = e.duration_ms ?? 0;
      const patch: Partial<TrajectoryEvent> = {
        type: 'tool',
        status:
          e.status === 'error' || e.status === 'timeout'
            ? e.status
            : e.status === 'success'
              ? 'success'
              : 'running',
        name: e.name,
        title: e.name,
        output: e.result ?? e.result_raw,
        durationMs,
        wallTime: wall(e.started_at),
        endedAt: e.ended_at,
      };
      // 无 start 帧时新增并分配序号；否则只合并，不重复入账。
      const fallbackTs = nextTs();
      upsert(
        {
          key,
          id: e.tool_call_id,
          ts: fallbackTs,
          ...patch,
          toolCallId: e.tool_call_id,
          startedAt: e.started_at,
        } as TrajectoryEvent,
        (cur) => ({ ...cur, ...patch }),
      );
    },
    [upsert, nextTs],
  );

  const recordArtifact = useCallback(() => {
    const key = `artifact:${seqRef.current}`;
    upsert({
      key,
      id: key,
      ts: nextTs(),
      wallTime: wall(),
      type: 'artifact',
      title: '图表',
      text: '图表已内联到正文',
    });
  }, [upsert, nextTs]);

  /**
   * 文本气泡终态收口：把仍在流入（status=running）的思考/正文统一改为终态。
   * 历史 seed / 已完成的气泡不带 running，不会被误伤。
   */
  const finalizeStreamingText = useCallback((status: 'success' | 'error') => {
    setEvents((prev) => prev.map((e) =>
      (e.type === 'thinking' || e.type === 'assistant') && e.status === 'running'
        ? { ...e, status }
        : e,
    ));
  }, []);

  const recordDone = useCallback(
    (reply: PostMessageResponse | undefined) => {
      // done 帧到达：本轮文本气泡流入结束，耗时定格在最后一帧 elapsed_ms，状态收口成功。
      finalizeStreamingText('success');
      const key = `done:${seqRef.current}`;
      const duration = reply?.duration_ms ?? undefined;
      upsert({
        key,
        id: key,
        ts: nextTs(),
        wallTime: wall(reply?.assistant_message?.created_at),
        type: 'done',
        status: 'success',
        text: duration != null ? `完成 · ${duration}ms` : '完成',
        durationMs: duration,
      });
    },
    [upsert, nextTs, finalizeStreamingText],
  );

  /** 历史消息 seed：只补 knownKeysRef 里没有的 key，不覆盖实时已合并的内容。 */
  const seedFromMessages = useCallback((list: ChatMessage[]) => {
    for (const m of list) {
      if (m.role === 'user' && m.id) {
        upsert({
          key: `user:${m.id}`, id: m.id, ts: nextTs(), wallTime: wall(m.created_at), type: 'user',
          text: m.content, messageId: m.id,
        });
        continue;
      }
      if (m.kind === 'tool_card' || m.role === 'tool') {
        const tc = m.tool_call;
        if (!tc) continue;
        const callId = tc.id || m.id;
        upsert({
          key: `tool:${callId}`, id: callId, ts: nextTs(), wallTime: wall(m.created_at), type: 'tool',
          name: tc.name, title: tc.name,
          status: tc.status === 'pending' ? 'pending' : tc.status,
          durationMs: tc.duration_ms ?? undefined,
          input: tc.arguments ?? tc.arguments_raw,
          output: tc.result ?? tc.result_raw,
          toolCallId: callId, startedAt: m.created_at,
        });
        continue;
      }
      if (m.role === 'assistant' && m.id) {
        const type = m.kind === 'thinking' ? 'thinking' : 'assistant';
        upsert({
          key: `msg:${m.id}`, id: m.id, ts: nextTs(), wallTime: wall(m.created_at), type,
          // 历史消息已落库、流入结束，显式收口为 success，不显示进行中。
          status: 'success',
          // 思考耗时从落库 stats 恢复（刷新后仍有值）；无数据留空，不造假。
          durationMs: type === 'thinking' ? m.stats?.thinking_duration_ms : undefined,
          text: m.content, messageId: m.id,
        });
      }
    }
  }, [upsert, nextTs]);

  return {
    events,
    reset,
    recordUser,
    recordDelta,
    recordToolStart,
    recordToolEnd,
    recordArtifact,
    recordDone,
    finalizeStreamingText,
    seedFromMessages,
  };
}
