/**
 * 账本单一 ingest 管道测试：覆盖实时帧累积、权威快照重建、幂等去重。
 * 用真实事件形状驱动 hook，不 mock、不打桩执行缝。
 *
 * 根因场景：三套消费路径（send 回调 / onLive / seed）硬拼去重 →
 * 重复轮次 + 残留进行中。现在统一经 ingest/rebuild 收口。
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

const doneReply = {
  session_id: 's',
  assistant_message: { id: 'a1', content: '', created_at: '' },
  tool_calls: [],
  usage: { prompt_tokens: 1, completion_tokens: 1, total_tokens: 2 },
  iterations: 1,
  duration_ms: 7343,
};

describe('useTrajectoryRecorder 去重', () => {
  it('实时 ingest 的用户/工具/正文，权威快照重建同一批消息不产生第二轮', () => {
    const { result } = renderHook(() => useTrajectoryRecorder());

    // 1) 本标签页发送：实时流逐帧 ingest
    act(() => {
      result.current.ingest({ kind: 'user', event: { message_id: 'u1', content: '查看本周的工时' } });
      result.current.ingest({ kind: 'tool_start', event: toolFrame('tc1', 452) });
      result.current.ingest({ kind: 'tool_end', event: toolFrame('tc1', 452) });
      result.current.ingest({ kind: 'assistant_delta', event: { message_id: 'a1', delta: '没有查到工时记录' } });
      result.current.ingest({ kind: 'done', reply: doneReply });
    });
    const afterLive = result.current.events.length;

    // 2) done 快照 / refetch 拉回同一轮持久化消息：重建后账本不重复
    const history: ChatMessage[] = [
      { id: 'u1', role: 'user', content: '查看本周的工时' },
      { id: 'tool-card-tc1', role: 'tool', kind: 'tool_card', tool_call: { id: 'tc1', name: 'search_platform_api', status: 'success', duration_ms: 452 } },
      { id: 'a1', role: 'assistant', kind: 'message', content: '没有查到工时记录' },
    ];
    act(() => result.current.rebuild(history));

    expect(result.current.events).toHaveLength(afterLive);
    // 只有一个 user 事件 → 只有一轮
    expect(result.current.events.filter((e) => e.type === 'user')).toHaveLength(1);
  });

  it('权威快照重建含思考耗时，历史文本显式 success 不显示进行中', () => {
    const { result } = renderHook(() => useTrajectoryRecorder());
    act(() => {
      result.current.rebuild([
        { id: 'a1', role: 'assistant', kind: 'message', content: '正文', stats: { duration_ms: 6000 } },
        { id: 't1', role: 'assistant', kind: 'thinking', content: '思考', stats: { thinking_duration_ms: 2453 } },
      ]);
    });
    const texts = result.current.events.filter((e) => e.type === 'assistant' || e.type === 'thinking');
    expect(texts).toHaveLength(2);
    expect(texts.every((e) => e.status === 'success')).toBe(true);
    expect(texts.find((e) => e.type === 'thinking')?.durationMs).toBe(2453);
    // 正文耗时也从落库 stats 恢复，不再因 rebuild 变空
    expect(texts.find((e) => e.type === 'assistant')?.durationMs).toBe(6000);
  });

  it('快照重建后再 ingest done：done 行耗时/时戳来自 reply，不回退为 1970', () => {
    const { result } = renderHook(() => useTrajectoryRecorder());
    const created = '2026-11-23T02:00:00.000Z';
    act(() => {
      result.current.rebuild([
        { id: 'a1', role: 'assistant', kind: 'message', content: '正文' },
        { id: 'u1', role: 'user', content: '问题', created_at: created },
      ]);
      // ChatThread 的顺序：先 rebuild 快照，再 ingest done（耗时/时戳由 reply 写入）
      result.current.ingest({
        kind: 'done',
        reply: {
          ...doneReply,
          duration_ms: 6000,
          assistant_message: { id: 'a1', content: '', created_at: created },
        },
      });
    });
    const done = result.current.events.find((e) => e.key === 'done');
    expect(done?.durationMs).toBe(6000);
    expect(done?.text).toBe('完成 · 6000ms');
    expect(done?.wallTime).toBe(Date.parse(created));
  });
});

describe('useTrajectoryRecorder 文本流式耗时与状态', () => {
  it('delta 合并后端 elapsed_ms：首帧 0、后续递增，流入中状态为 running', () => {
    const { result } = renderHook(() => useTrajectoryRecorder());
    act(() => {
      result.current.ingest({ kind: 'assistant_delta', event: { message_id: 'a1', delta: '你', elapsed_ms: 0 } });
      result.current.ingest({ kind: 'assistant_delta', event: { message_id: 'a1', delta: '好', elapsed_ms: 120 } });
    });
    const msg = result.current.events.find((e) => e.type === 'assistant');
    expect(msg?.text).toBe('你好');
    expect(msg?.durationMs).toBe(120);
    expect(msg?.status).toBe('running');
  });

  it('done 收口本轮所有流入文本为 success，耗时定格末帧', () => {
    const { result } = renderHook(() => useTrajectoryRecorder());
    act(() => {
      result.current.ingest({ kind: 'thinking_delta', event: { message_id: 't1', delta: '思考', elapsed_ms: 30 } });
      result.current.ingest({ kind: 'assistant_delta', event: { message_id: 'a1', delta: '正文', elapsed_ms: 90 } });
      result.current.ingest({ kind: 'done', reply: doneReply });
    });
    const texts = result.current.events.filter((e) => e.type === 'thinking' || e.type === 'assistant');
    expect(texts).toHaveLength(2);
    expect(texts.every((e) => e.status === 'success')).toBe(true);
    expect(texts.find((e) => e.type === 'thinking')?.durationMs).toBe(30);
    expect(texts.find((e) => e.type === 'assistant')?.durationMs).toBe(90);
  });

  it('error / abort 收口本轮所有流入文本', () => {
    const { result } = renderHook(() => useTrajectoryRecorder());
    act(() => {
      result.current.ingest({ kind: 'assistant_delta', event: { message_id: 'a1', delta: '正文', elapsed_ms: 50 } });
      result.current.ingest({ kind: 'error', error: new Error('boom') });
    });
    expect(result.current.events.find((e) => e.type === 'assistant')?.status).toBe('error');
  });

  it('段结束空终帧按段收口为 success，无需等整轮 done', () => {
    const { result } = renderHook(() => useTrajectoryRecorder());
    act(() => {
      // 两段思考 + 一段正文各自流入
      result.current.ingest({ kind: 'thinking_delta', event: { message_id: 't1', delta: '先想', elapsed_ms: 0 } });
      result.current.ingest({ kind: 'thinking_delta', event: { message_id: 't1~2', delta: '再想', elapsed_ms: 10 } });
      result.current.ingest({ kind: 'assistant_delta', event: { message_id: 'a1', delta: '正文', elapsed_ms: 20 } });
      // 后端补发的段结束空终帧（final=true, delta=""）：只收口对应段
      result.current.ingest({ kind: 'thinking_delta', event: { message_id: 't1~2', delta: '', final: true, elapsed_ms: 2453 } });
      result.current.ingest({ kind: 'assistant_delta', event: { message_id: 'a1', delta: '', final: true, elapsed_ms: 6000 } });
    });
    const texts = result.current.events.filter((e) => e.type === 'thinking' || e.type === 'assistant');
    // t1 未收口仍 running，t1~2 与 a1 已被空终帧收口
    expect(texts.find((e) => e.id === 't1')?.status).toBe('running');
    const t2 = texts.find((e) => e.id === 't1~2');
    expect(t2?.status).toBe('success');
    expect(t2?.durationMs).toBe(2453);
    const a1 = texts.find((e) => e.id === 'a1');
    expect(a1?.status).toBe('success');
    expect(a1?.durationMs).toBe(6000);
    // 空终帧不产生新气泡/事件，文本不丢
    expect(texts).toHaveLength(3);
    expect(t2?.text).toBe('再想');
    expect(a1?.text).toBe('正文');
  });

  it('段结束空终帧重放两次幂等，不回滚已 success 的段', () => {
    const { result } = renderHook(() => useTrajectoryRecorder());
    act(() => {
      result.current.ingest({ kind: 'assistant_delta', event: { message_id: 'a1', delta: '正文', elapsed_ms: 20 } });
      result.current.ingest({ kind: 'assistant_delta', event: { message_id: 'a1', delta: '', final: true, elapsed_ms: 6000 } });
      result.current.ingest({ kind: 'assistant_delta', event: { message_id: 'a1', delta: '', final: true, elapsed_ms: 6000 } });
    });
    const a1 = result.current.events.find((e) => e.type === 'assistant');
    expect(a1?.status).toBe('success');
    expect(a1?.durationMs).toBe(6000);
    expect(result.current.events.filter((e) => e.type === 'assistant')).toHaveLength(1);
  });

  it('收口后迟到的 partial 只补文本，不把 success 改回 running、不搬动时间轴', () => {
    const { result } = renderHook(() => useTrajectoryRecorder());
    act(() => {
      result.current.ingest({ kind: 'assistant_delta', event: { message_id: 'a1', delta: '正文', elapsed_ms: 20 } });
      result.current.ingest({ kind: 'assistant_delta', event: { message_id: 'a1', delta: '', final: true, elapsed_ms: 6000 } });
      // SSE 重连/跨标签回放送来终帧之前的 partial
      result.current.ingest({ kind: 'assistant_delta', event: { message_id: 'a1', delta: '补字', elapsed_ms: 30 } });
    });
    const a1 = result.current.events.find((e) => e.type === 'assistant');
    expect(a1?.status).toBe('success');
    expect(a1?.text).toBe('正文补字');
    expect(a1?.durationMs).toBe(6000);
    // 只有一条事件，时间轴位置未被迟到 partial 搬动
    expect(result.current.events.filter((e) => e.type === 'assistant')).toHaveLength(1);
  });
});

describe('useTrajectoryRecorder 快照恢复 artifact', () => {
  it('权威快照重建从工具卡产出物 + 正文锚点恢复 artifact，不再消失', () => {
    const { result } = renderHook(() => useTrajectoryRecorder());
    // 快照形状与 getMessages wire 一致：run_python 工具卡结果带 artifacts，
    // 正文用 [[图:关键词]] 锚点引用。这与对话页恢复图表的数据源完全相同。
    const toolCard: ChatMessage = {
      id: 'tool-card-tc1', role: 'tool', kind: 'tool_card',
      tool_call: {
        id: 'tc1', name: 'run_python', status: 'success',
        result: {
          artifacts: [
            { id: 'art1', kind: 'chart', title: '全部助理列表', mime: 'image/png', payload: {}, file_name: 'a.png', size: 10 },
          ],
        },
      } as NonNullable<ChatMessage['tool_call']>,
    };
    const body: ChatMessage = {
      id: 'a1', role: 'assistant', kind: 'message',
      content: '共 9 个助理，如下：[[图:全部助理列表]]',
    };
    act(() => result.current.rebuild([toolCard, body]));

    const arts = result.current.events.filter((e) => e.type === 'artifact');
    expect(arts).toHaveLength(1);
    expect(arts[0].key).toBe('artifact:tc1:全部助理列表');
    expect(arts[0].title).toBe('全部助理列表');
    expect(arts[0].text).toBe('图表已内联到正文');
  });

  it('无锚点或无产出物时不凭空造 artifact 事件', () => {
    const { result } = renderHook(() => useTrajectoryRecorder());
    const toolCard: ChatMessage = {
      id: 'tool-card-tc1', role: 'tool', kind: 'tool_card',
      tool_call: { id: 'tc1', name: 'run_python', status: 'success', result: { artifacts: [{ id: 'a', title: '图' }] } } as NonNullable<ChatMessage['tool_call']>,
    };
    act(() => result.current.rebuild([toolCard, {
      id: 'a1', role: 'assistant', kind: 'message', content: '正文没有锚点',
    }]));
    expect(result.current.events.filter((e) => e.type === 'artifact')).toHaveLength(0);
  });
});

describe('useTrajectoryRecorder 幂等', () => {
  it('同一帧重放两次不重复入账（user / tool / delta / artifact）', () => {
    const { result } = renderHook(() => useTrajectoryRecorder());
    const artifact = {
      message_id: 'a1', tool_call_id: 'tc1', anchor: '图1',
      artifact: { id: 'art1', kind: 'chart', title: '图1', mime: 'image/png', payload: {}, file_name: 'a.png', size: 10 },
    };
    act(() => {
      result.current.ingest({ kind: 'user', event: { message_id: 'u1', content: 'hi' } });
      result.current.ingest({ kind: 'user', event: { message_id: 'u1', content: 'hi' } });
      result.current.ingest({ kind: 'tool_end', event: toolFrame('tc1', 100) });
      result.current.ingest({ kind: 'tool_end', event: toolFrame('tc1', 100) });
      result.current.ingest({ kind: 'artifact_inline', event: artifact });
      result.current.ingest({ kind: 'artifact_inline', event: artifact });
      result.current.ingest({ kind: 'done', reply: doneReply });
      result.current.ingest({ kind: 'done', reply: doneReply });
    });
    expect(result.current.events.filter((e) => e.type === 'user')).toHaveLength(1);
    expect(result.current.events.filter((e) => e.type === 'tool')).toHaveLength(1);
    expect(result.current.events.filter((e) => e.type === 'artifact')).toHaveLength(1);
    expect(result.current.events.filter((e) => e.type === 'done')).toHaveLength(1);
  });

  it('同一 base id 的多段 thinking 各自独立入账，顺序稳定', () => {
    const { result } = renderHook(() => useTrajectoryRecorder());
    act(() => {
      result.current.ingest({ kind: 'thinking_delta', event: { message_id: 't1', delta: '先想', elapsed_ms: 0 } });
      result.current.ingest({ kind: 'thinking_delta', event: { message_id: 't1~2', delta: '再想', elapsed_ms: 0 } });
      result.current.ingest({ kind: 'thinking_delta', event: { message_id: 't1~3', delta: '最后想', elapsed_ms: 0 } });
    });
    const thinks = result.current.events.filter((e) => e.type === 'thinking');
    expect(thinks).toHaveLength(3);
    expect(thinks.map((e) => e.text)).toEqual(['先想', '再想', '最后想']);
    expect(thinks[0].ts).toBeLessThan(thinks[1].ts);
    expect(thinks[1].ts).toBeLessThan(thinks[2].ts);
  });

  it('同一分段内连续 delta 合并进一条事件，文本累加', () => {
    const { result } = renderHook(() => useTrajectoryRecorder());
    act(() => {
      result.current.ingest({ kind: 'thinking_delta', event: { message_id: 't1~2', delta: '你', elapsed_ms: 0 } });
      result.current.ingest({ kind: 'thinking_delta', event: { message_id: 't1~2', delta: '好', elapsed_ms: 20 } });
    });
    const thinks = result.current.events.filter((e) => e.type === 'thinking');
    expect(thinks).toHaveLength(1);
    expect(thinks[0].text).toBe('你好');
    expect(thinks[0].durationMs).toBe(20);
  });
});
