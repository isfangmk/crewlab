/**
 * 记录器去重测试：覆盖「实时流先记一轮 + 历史 seed 后补」不得重复的根因场景。
 * 用真实事件形状驱动 hook，不 mock、不打桩执行缝。
 */
import { describe, expect, it } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { useTrajectoryRecorder } from './useTrajectoryRecorder';
import type { ChatMessage, ToolStreamEvent } from '@/api/chat';

const toolFrame = (id: string, durationMs: number): ToolStreamEvent => ({
  tool_call_id: id,
  name: 'search_platform_api',
  status: 'success',
  started_at: '2026-11-22T05:00:00.000Z',
  ended_at: '2026-11-22T05:00:00.400Z',
  duration_ms: durationMs,
  arguments: { q: '工时' },
  result: { total: 0 },
});

describe('useTrajectoryRecorder 去重', () => {
  it('实时先记录的用户/工具/正文，seed 同一批历史消息不产生第二轮', () => {
    const { result } = renderHook(() => useTrajectoryRecorder());

    // 1) 本标签页发送：实时流先记一轮
    act(() => {
      result.current.recordUser({ message_id: 'u1', content: '查看本周的工时' });
      result.current.recordToolStart(toolFrame('tc1', 452));
      result.current.recordToolEnd(toolFrame('tc1', 452));
      result.current.recordDelta({ message_id: 'a1', delta: '没有查到工时记录' }, 'assistant');
      result.current.recordDone({ session_id: 's', assistant_message: { id: 'a1', content: '', created_at: '' }, tool_calls: [], usage: { prompt_tokens: 1, completion_tokens: 1, total_tokens: 2 }, iterations: 1, duration_ms: 7343 });
    });
    const afterLive = result.current.events.length;

    // 2) refetch 拉回同一轮的持久化消息：seed 不得重复入账
    const history: ChatMessage[] = [
      { id: 'u1', role: 'user', content: '查看本周的工时' },
      { id: 'tool-card-tc1', role: 'tool', kind: 'tool_card', tool_call: { id: 'tc1', name: 'search_platform_api', status: 'success', duration_ms: 452 } },
      { id: 'a1', role: 'assistant', kind: 'message', content: '没有查到工时记录' },
    ];
    act(() => result.current.seedFromMessages(history));

    expect(result.current.events).toHaveLength(afterLive);
    // 只有一个 user 事件 → 只有一轮
    expect(result.current.events.filter((e) => e.type === 'user')).toHaveLength(1);
  });

  it('seed 先、实时后：实时 delta 仍合并进已有正文，不新增重复气泡', () => {
    const { result } = renderHook(() => useTrajectoryRecorder());
    act(() => {
      result.current.seedFromMessages([{ id: 'a1', role: 'assistant', kind: 'message', content: '已在库' }]);
    });
    act(() => {
      result.current.recordDelta({ message_id: 'a1', delta: '，流式追加' }, 'assistant');
    });
    const msgs = result.current.events.filter((e) => e.type === 'assistant');
    expect(msgs).toHaveLength(1);
    expect(msgs[0].text).toBe('已在库，流式追加');
  });
});
