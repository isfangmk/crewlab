// useNotifications — 在登录态下挂载一个全局通知连接（每标签页一条）。
//
// 把后端通知翻译成既有 window 事件（chatLiveBus），各页面复用原有处理逻辑：
//   chat_refetch / approval_decided / graph_finished → requestChatRefetch + emitChatLive
//   turn_started → emitChatLive(turn_started)，已打开该会话的标签立即 attach 续流
//   graph_created → emitChatLive(graph_created)，工作台据此切到新图
//   graph_deleted → emitChatLive(graph_deleted)，工作台清掉已删图的选中/聚焦快照
//   knowledge_sync_done / eval_run_done → 对应页面的 refetch 事件
//
// 连接本身只建一条，与本页路由无关；uid 由后端从登录态解析，客户端无法伪造。

import { useEffect } from 'react';
import { subscribeNotifications, type NotificationKind } from '@/api/notifications';
import { useAuth } from '@/store/auth';
import { emitChatLive, requestChatRefetch } from '@/lib/chatLiveBus';

export const KNOWLEDGE_SYNC_EVENT = 'ongrid:knowledge-sync-done';
export const EVAL_RUN_EVENT = 'ongrid:eval-run-done';
/** 新审批单待办：payload { approval_id, session_id }，侧栏 badge 与审批页据此刷新。 */
export const APPROVAL_CREATED_EVENT = 'ongrid:approval-created';
/** 审批已决：侧栏 badge 据此重拉（待办 -1）。 */
export const APPROVAL_DECIDED_EVENT = 'ongrid:approval-decided';
/** 会话队列变更：payload { session_id, action, total }，ChatThread 据此刷新队列条。 */
export const CHAT_QUEUE_CHANGED_EVENT = 'chat_queue_changed';

export function useNotifications(): void {
  const token = useAuth((s) => s.token);
  useEffect(() => {
    if (!token) return;
    const stop = subscribeNotifications((kind: NotificationKind, payload) => {
      switch (kind) {
        case 'turn_started':
          // 另一标签发起了新回合：本标签若开着同一会话，据此立即 attach 续流。
          if (typeof payload.session_id === 'string') {
            emitChatLive({ type: 'turn_started', sessionId: payload.session_id });
          }
          break;
        case 'chat_refetch':
        case 'graph_finished':
          requestChatRefetch();
          if (kind === 'graph_finished' && typeof payload.graph_uid === 'string') {
            emitChatLive({ type: 'graph_created', graphUid: payload.graph_uid });
          }
          break;
        case 'approval_decided':
          if (typeof payload.approval_id === 'string') {
            emitChatLive({ type: 'approval_decided', approvalId: payload.approval_id });
          }
          // 审批已决也要刷 badge（待办 -1），与新建审批共用一个重拉入口。
          window.dispatchEvent(new Event(APPROVAL_DECIDED_EVENT));
          requestChatRefetch();
          break;
        case 'approval_created':
          // 审批专属事件，不复用 CHAT_REFETCH_EVENT（避免语义泛化）：
          // 侧栏 badge 与审批页各自订阅此事件重拉权威数据。
          window.dispatchEvent(new CustomEvent(APPROVAL_CREATED_EVENT, { detail: payload }));
          break;
        case 'graph_created':
          if (typeof payload.graph_uid === 'string') {
            emitChatLive({ type: 'graph_created', graphUid: payload.graph_uid });
          }
          break;
        case 'graph_updated':
          // 与 graph_created 分开：语义是「已打开的图变了」，工作台据此静默重拉，不切图。
          if (typeof payload.graph_uid === 'string') {
            emitChatLive({ type: 'graph_updated', graphUid: payload.graph_uid });
          }
          break;
        case 'graph_deleted':
          if (typeof payload.graph_uid === 'string') {
            emitChatLive({ type: 'graph_deleted', graphUid: payload.graph_uid });
          }
          break;
        case 'knowledge_sync_done':
          window.dispatchEvent(new Event(KNOWLEDGE_SYNC_EVENT));
          break;
        case 'eval_run_done':
          window.dispatchEvent(new Event(EVAL_RUN_EVENT));
          break;
        case 'queue_changed':
          window.dispatchEvent(new CustomEvent(CHAT_QUEUE_CHANGED_EVENT, { detail: payload }));
          break;
      }
    });
    return stop;
  }, [token]);
}
