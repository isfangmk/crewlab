// 会话内审批卡与审批页权威状态对齐的公共状态机。
//
// PendingApprovalCard / UserInputCard 曾各写一份：getApproval 拉取 → 状态映射 →
// idle/busy 时 2s 短轮询 → visibility 变化再同步 → 终态通知消息列表重拉。
// 这段流程逐字一致，只有「payload 怎么投影到本卡片」与「executed 时要不要显示结果」
// 两张卡片不同，故沉到 hook，差异留作入参。

import { useEffect, useRef, useState } from 'react';
import { streamApproveApproval, getApproval } from '@/api/approvals';
import type { UserInputAnswer } from '@/api/approvals';
import { emitChatLive, requestChatRefetch } from '@/lib/chatLiveBus';
import type { StatusTone } from '@/components/ui/StatusPill';

export type ApprovalSyncState = 'loading' | 'idle' | 'busy' | 'done' | 'rejected' | 'error' | 'stale';

/** 两张审批卡的状态胶囊：tone 逐状态一致，文案按卡传入。 */
export type ApprovalPillLabels = Record<'done' | 'rejected' | 'error' | 'busy' | 'stale' | 'loading' | 'idle', { zh: string; en: string }>;

export function approvalPill(
  state: ApprovalSyncState,
  labels: ApprovalPillLabels,
  tr: (zh: string, en: string) => string,
): { tone: StatusTone; label: string; pulse?: boolean } {
  const toneByState: Record<ApprovalSyncState, StatusTone> = {
    done: 'ok', rejected: 'neutral', error: 'danger', busy: 'info',
    stale: 'neutral', loading: 'neutral', idle: 'warn',
  };
  const m = labels[state];
  return {
    tone: toneByState[state],
    label: tr(m.zh, m.en),
    ...(state === 'busy' ? { pulse: true } : {}),
  };
}

import type { StreamCallbacks } from '@/api/chat';

/** 审批续跑时把 SSE 进度事件转给会话总线，两卡完全一致。 */
export const approvalLiveHandlers: Pick<
  StreamCallbacks,
  'onThinkingDelta' | 'onAssistantDelta' | 'onToolStart' | 'onToolEnd' | 'onArtifactInline' | 'onApprovalPending'
> = {
  onThinkingDelta: (event) => emitChatLive({ type: 'thinking_delta', event }),
  onAssistantDelta: (event) => emitChatLive({ type: 'assistant_delta', event }),
  onToolStart: (event) => emitChatLive({ type: 'tool_start', event }),
  onToolEnd: (event) => emitChatLive({ type: 'tool_end', event }),
  onArtifactInline: (event) => emitChatLive({ type: 'artifact_inline', event }),
  onApprovalPending: (event) => emitChatLive({ type: 'approval_pending', event }),
};

/** 两张审批卡共用的「批准/提交 → SSE 续跑 → 收口」流程骨架。
 *  差异只在请求 opts（trustScope / answer）与拿到结果后的额外副作用，
 *  成功时的额外副作用由 onSuccess 在非 failed 分支回调；
 *  onResult 则在任意非空结果上都回调（提交卡据此记住用户回答，失败时也要记住）。
 */
export async function streamApproval({
  approvalID,
  requestOpts,
  setState,
  setErrText,
  onResult,
  onSuccess,
}: {
  approvalID: string;
  requestOpts: { trustScope?: 'tool' | 'all'; answer?: UserInputAnswer };
  setState: (state: ApprovalSyncState) => void;
  setErrText: (text: string) => void;
  onResult?: (approval: Approval) => void;
  onSuccess?: (approval: Approval) => void;
}) {
  setState('busy');
  emitChatLive({ type: 'approval_decided', approvalId: approvalID });
  emitChatLive({ type: 'busy', busy: true });
  try {
    const approval = await streamApproveApproval(
      approvalID, '', approvalLiveHandlers, requestOpts,
    );
    if (approval === null) throw new Error('审批流未返回 approval_done');
    onResult?.(approval);
    if (approval.status === 'failed') {
      setState('error');
      setErrText(approval.result ?? 'failed');
    } else {
      setState('done');
      onSuccess?.(approval);
    }
    emitChatLive({ type: 'turn_done' });
    requestChatRefetch();
  } catch (e) {
    setState('error');
    setErrText((e as Error).message);
  } finally {
    emitChatLive({ type: 'busy', busy: false });
  }
}

type Approval = Awaited<ReturnType<typeof getApproval>>;

export function useApprovalSync({
  approvalID,
  applyPayload,
  onExecuted,
}: {
  approvalID: string;
  /** 把审批 payload 投影到卡片自身状态；抛错按 stale 处理（404/不可达同理）。 */
  applyPayload: (approval: Approval) => void;
  /** executed 时额外处理（如展示工具结果）；UserInputCard 不需要。 */
  onExecuted?: (approval: Approval) => void;
}) {
  const [state, setState] = useState<ApprovalSyncState>('loading');
  const [errText, setErrText] = useState('');

  // 回调用 ref 持有：effect 只依赖 approvalID，与原来的 [approvalID] 口径一致，
  // 避免父组件每次渲染重建回调时反复重订阅/重拉。
  const applyPayloadRef = useRef(applyPayload);
  applyPayloadRef.current = applyPayload;
  const onExecutedRef = useRef(onExecuted);
  onExecutedRef.current = onExecuted;

  useEffect(() => {
    let alive = true;
    let pollTimer: number | undefined;

    const applyStatus = (a: Approval, notify: boolean) => {
      if (a.status === 'executed') {
        setState('done');
        onExecutedRef.current?.(a);
        if (notify) requestChatRefetch();
        return 'terminal';
      }
      if (a.status === 'rejected') {
        setState('rejected');
        if (notify) requestChatRefetch();
        return 'terminal';
      }
      if (a.status === 'failed') {
        setState('error');
        setErrText(a.result ?? 'failed');
        if (notify) requestChatRefetch();
        return 'terminal';
      }
      if (a.status === 'approved') {
        setState('busy');
        return 'busy';
      }
      setState('idle');
      return 'idle';
    };

    const sync = (notifyOnTerminal: boolean) => {
      getApproval(approvalID)
        .then((a) => {
          if (!alive) return;
          applyPayloadRef.current(a);
          const phase = applyStatus(a, notifyOnTerminal);
          if (phase === 'idle' || phase === 'busy') {
            schedulePoll();
          }
        })
        .catch(() => {
          // 404 或不可达：不再展示死按钮
          if (alive) setState('stale');
        });
    };

    const schedulePoll = () => {
      if (pollTimer !== undefined) window.clearTimeout(pollTimer);
      pollTimer = window.setTimeout(() => {
        if (!alive) return;
        if (document.visibilityState !== 'visible') {
          schedulePoll();
          return;
        }
        sync(true);
      }, 2000);
    };

    const onVisibility = () => {
      if (document.visibilityState === 'visible') sync(true);
    };

    sync(false);
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      alive = false;
      if (pollTimer !== undefined) window.clearTimeout(pollTimer);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [approvalID]);

  return { state, setState, errText, setErrText };
}
