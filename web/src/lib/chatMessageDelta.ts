/**
 * 消息列表第二投影的共享 reducer：send 回调与 onLive 总线统一走这里更新 messages，
 * 消除此前两处 pending 收口规则、tool_start 去重、tool card id 生成的分叉。
 *
 * 账本（trajectoryIngest）是事件真相源；messages 是对话渲染视图，两者由同一个
 * ChatTurnAction 驱动，但各自保留不同的 merge 语义（messages 要管 pending/审批卡）。
 * 本阶段不把 messages 完全由账本派生，只收敛「同一 action 如何改 messages」到一处。
 */
import type {
  ChatMessage,
  ChatTurnAction,
  ToolStreamEvent,
} from '@/api/chat';
import { clearAllPending, clearPendingExcept } from './messagePending';

/** 与后端 tool-card-<tool_call_id> 落库 id 一致。 */
export function toolCardId(toolCallId: string): string {
  return `tool-card-${toolCallId}`;
}

/** 收到正文增量的消息投影：先收口其余 pending，再就地累加或新建。 */
function applyDelta(
  list: ChatMessage[],
  messageId: string,
  delta: string,
  partial: boolean | undefined,
  kind: 'thinking' | 'message',
  final: boolean | undefined,
): ChatMessage[] {
  // 段流入结束空终帧：只把该气泡 pending 清掉（内容已由 partial 帧累加完），
  // 不为从未出现过的空帧新建气泡。
  if (final === true && delta === '') {
    return list.map((m) => (m.id === messageId && m.pending ? { ...m, pending: false } : m));
  }
  // 新气泡开写即收口其余气泡的 pending（收尾帧被后端去重跳过，等不到）。
  const closed = clearPendingExcept(list, messageId);
  const idx = closed.findIndex((m) => m.id === messageId);
  if (idx >= 0) {
    const next = closed.slice();
    const cur = next[idx];
    next[idx] = {
      ...cur,
      content: `${cur.content ?? ''}${delta}`,
      pending: partial === true,
      kind: kind === 'thinking' ? 'thinking' : cur.kind,
    };
    return next;
  }
  return [
    ...closed,
    {
      id: messageId,
      role: 'assistant',
      content: delta,
      pending: partial === true,
      ...(kind === 'thinking' ? { kind: 'thinking' as const } : {}),
      // 流式合成卡先记本地首达时刻，refetch 后以服务端为准
      created_at: new Date().toISOString(),
    },
  ];
}

function toolCardFromStart(t: ToolStreamEvent): ChatMessage {
  return {
    id: toolCardId(t.tool_call_id),
    role: 'tool',
    kind: 'tool_card',
    // 工具返回前回合未收口：禁点草稿卡的执行按钮；done 时统一清 pending
    pending: true,
    created_at: new Date().toISOString(),
    tool_call: {
      id: t.tool_call_id,
      name: t.name,
      device_id: t.device_id,
      status: 'pending',
      arguments: t.arguments,
      arguments_raw: t.arguments_raw,
    },
  };
}

function applyToolEnd(list: ChatMessage[], t: ToolStreamEvent): ChatMessage[] {
  const targetId = toolCardId(t.tool_call_id);
  return list.map((m) =>
    m.id === targetId
      ? {
          ...m,
          tool_call: {
            id: t.tool_call_id,
            name: t.name,
            device_id: t.device_id,
            status: t.status,
            duration_ms: t.duration_ms,
            error: t.error,
            // 保留 tool_start 的参数，合入结果
            arguments: m.tool_call?.arguments ?? t.arguments,
            arguments_raw: m.tool_call?.arguments_raw ?? t.arguments_raw,
            result: t.result,
            result_raw: t.result_raw,
          },
        }
      : m,
  );
}

/**
 * 把一个动作投影到 messages 列表。返回 null 表示该动作不改 messages
 * （账本事件、artifact、approval 等由各自副作用处理）。
 */
export function applyChatMessageDelta(list: ChatMessage[], action: ChatTurnAction): ChatMessage[] | null {
  switch (action.kind) {
    case 'user': {
      const e = action.event;
      if (!e.message_id) return null;
      // 本标签 send 由 onUserMessage 回调建乐观气泡并换成落库 id；跨标签 attach
      // 的 user_message 帧走这里补出用户气泡。按 id 去重，避免重放/回填插出两条。
      if (list.some((m) => m.id === e.message_id)) return null;
      return [
        ...list,
        {
          id: e.message_id,
          role: 'user',
          content: e.content,
          created_at: new Date().toISOString(),
          // 内部汇总消息带 kind，渲染层据此不显示成用户气泡。
          kind: e.kind === 'collab_summary' ? 'collab_summary' : undefined,
        },
      ];
    }
    case 'thinking_delta': {
      const e = action.event;
      if (!e.message_id || typeof e.delta !== 'string') return null;
      return applyDelta(list, e.message_id, e.delta, e.partial, 'thinking', e.final);
    }
    case 'assistant_delta': {
      const e = action.event;
      if (!e.message_id || typeof e.delta !== 'string') return null;
      return applyDelta(list, e.message_id, e.delta, e.partial, 'message', e.final);
    }
    case 'tool_start': {
      const card = toolCardFromStart(action.event);
      if (list.some((m) => m.id === card.id)) return null; // 跨标签回放去重
      return [...list, card];
    }
    case 'tool_end':
      return applyToolEnd(list, action.event);
    case 'done':
    case 'abort':
    case 'error':
      // 回合收口：清掉流式残留 pending，放开「猜你想问」等入口。
      return clearAllPending(list);
    default:
      return null;
  }
}
