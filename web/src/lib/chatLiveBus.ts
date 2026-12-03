import type {
  ApprovalPendingStreamEvent,
  ArtifactInlineStreamEvent,
  AssistantDeltaStreamEvent,
  CollaborationMember,
  ToolStreamEvent,
} from '@/api/chat';
import type { SseFrame } from '@/api/sse';

/** 审批续跑等非 send() SSE：把增量帧广播给当前 ChatThread。 */
export const CHAT_LIVE_EVENT = 'ongrid:chat-live';

export type ChatLiveDetail =
  // sessionId 有值时只作用于该会话：带外 attach 的 busy 切会话后不能解锁/锁住别的会话。
  | { type: 'busy'; busy: boolean; sessionId?: string }
  // 执行态（计划/排查）与聊天回合独立：带外启动，由执行锁按 uid 计数广播，
  // 避免被回合收口的 setSubmitting(false) 误清。
  | { type: 'exec'; busy: boolean }
  // 跨标签 attach 的整帧透传：不再挑字段 relay（挑字段会丢 user_message /
  // artifact_inline / elapsed_ms / done 快照），ChatThread 收到后统一 decode→ingest。
  | { type: 'turn_frame'; frame: SseFrame }
  | { type: 'thinking_delta'; event: AssistantDeltaStreamEvent }
  | { type: 'assistant_delta'; event: AssistantDeltaStreamEvent }
  | { type: 'tool_start'; event: ToolStreamEvent }
  | { type: 'tool_end'; event: ToolStreamEvent }
  | { type: 'artifact_inline'; event: ArtifactInlineStreamEvent }
  | { type: 'approval_pending'; event: ApprovalPendingStreamEvent }
  // 用户已对某条审批做出决定：会话据此收起「等待你确认」提示。
  | { type: 'approval_decided'; approvalId: string }
  // 协作成员变更（子代理在后台跑，主回合已结束）：通知总线带来，更新胶囊/面板。
  | { type: 'collaboration_updated'; sessionId: string; members: CollaborationMember[] }
  // 带外回合（审批续跑 / 跨标签 attach）收口：与 send() 的 onDone 对齐，
  // 清掉流式残留 pending，放开「猜你想问」等只在收口后可点的入口。
  | { type: 'turn_done' }
  // 另一标签/带外入口发起了新回合：已打开该会话的标签据此立即 attach 续流。
  // 带 turnId/source：source="queue" 是插话/排队触发的新回合，发起页无自己的 SSE 流，
  // 必须按 turnId attach；其余 source 维持原逻辑（发起页自己消费，不重复 attach）。
  | { type: 'turn_started'; sessionId: string; turnId: string; source: string };

export function emitChatLive(detail: ChatLiveDetail): void {
  window.dispatchEvent(new CustomEvent<ChatLiveDetail>(CHAT_LIVE_EVENT, { detail }));
}

// 消息列表需要重拉（带外补写落库后广播）。
export const CHAT_REFETCH_EVENT = 'ongrid:chat-refetch';

export function requestChatRefetch(): void {
  window.dispatchEvent(new Event(CHAT_REFETCH_EVENT));
}
