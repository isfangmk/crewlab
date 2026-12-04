/**
 * messages 第二投影的共享 reducer 测试：段结束空终帧只清 pending、不造空气泡；
 * 与账本（trajectoryIngest）共用同一 ChatTurnAction，但保留 messages 专属 merge 语义。
 * 用真实 ChatMessage/动作形状驱动，不 mock、不打桩执行缝。
 */
import { describe, expect, it } from 'vitest';
import { applyChatMessageDelta } from './chatMessageDelta';
import type { ChatMessage } from '@/api/chat';

describe('applyChatMessageDelta user 帧', () => {
  it('跨标签插话的 user_message 帧即时插入用户气泡，按 id 幂等去重', () => {
    const action = { kind: 'user' as const, event: { message_id: 'u-interject', content: '看下北京的天气' } };
    const list = applyChatMessageDelta([], action)!;
    expect(list).toHaveLength(1);
    expect(list[0]).toMatchObject({ id: 'u-interject', role: 'user', content: '看下北京的天气' });

    // 重放同一帧不再插入第二条
    const again = applyChatMessageDelta(list, action);
    expect(again).toBeNull();
  });
});

describe('applyChatMessageDelta 段结束空终帧', () => {
  it('delta 流入时新建/累加 pending 气泡，空终帧把该气泡 pending 清掉且内容不变', () => {
    let list: ChatMessage[] = [];
    list = applyChatMessageDelta(list, {
      kind: 'assistant_delta',
      event: { message_id: 'a1', delta: '正文', partial: true },
    })!;
    list = applyChatMessageDelta(list, {
      kind: 'assistant_delta',
      event: { message_id: 'a1', delta: '续写', partial: true },
    })!;
    expect(list).toHaveLength(1);
    expect(list[0].pending).toBe(true);
    expect(list[0].content).toBe('正文续写');

    list = applyChatMessageDelta(list, {
      kind: 'assistant_delta',
      event: { message_id: 'a1', delta: '', partial: false, final: true },
    })!;
    expect(list).toHaveLength(1);
    expect(list[0].pending).toBe(false);
    expect(list[0].content).toBe('正文续写');
  });

  it('思考段空终帧只清对应思考气泡 pending，不新建从未出现的空思考', () => {
    let list: ChatMessage[] = [
      { id: 't1', role: 'assistant', kind: 'thinking', content: '思考中', pending: true },
    ];
    // 已存在的思考气泡：清 pending
    list = applyChatMessageDelta(list, {
      kind: 'thinking_delta',
      event: { message_id: 't1', delta: '', partial: false, final: true },
    })!;
    expect(list.find((m) => m.id === 't1')?.pending).toBe(false);

    // 从未出现的 message_id：空终帧不新建气泡
    const before = list.length;
    list = applyChatMessageDelta(list, {
      kind: 'thinking_delta',
      event: { message_id: 'never', delta: '', partial: false, final: true },
    })!;
    expect(list).toHaveLength(before);
    expect(list.some((m) => m.id === 'never')).toBe(false);
  });

  it('空终帧重放幂等，已非 pending 的气泡不受影响', () => {
    const list: ChatMessage[] = [
      { id: 'a1', role: 'assistant', kind: 'message', content: '正文', pending: false },
    ];
    const out = applyChatMessageDelta(list, {
      kind: 'assistant_delta',
      event: { message_id: 'a1', delta: '', final: true },
    })!;
    expect(out).toEqual(list);
  });
});
