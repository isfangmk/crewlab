// 右侧子代理会话面板：与主对话同款渲染（MessageBubble）。
// 数据是真正的 chat session：先拉落库历史，再 attach 进行中的回合续流。
import { useEffect, useRef, useState } from 'react';
import {
  getMessages,
  getActiveTurn,
  openTurnEventStream,
  decodeChatFrame,
  type ChatMessage,
  type CollaborationMember,
} from '@/api/chat';
import { readSseFrames } from '@/api/sse';
import { applyChatMessageDelta } from '@/lib/chatMessageDelta';
import { MessageBubble } from '@/components/MessageBubble';
import { X } from 'lucide-react';

type Props = {
  member: CollaborationMember;
  onClose: () => void;
  tr: (zh: string, en: string) => string;
};

export function SubAgentPanel({ member, onClose, tr }: Props) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [running, setRunning] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const sessionId = member.session_id;

  useEffect(() => {
    if (!sessionId || sessionId === 'pending') return;
    const controller = new AbortController();
    let alive = true;

    (async () => {
      setErr(null);
      try {
        const history = await getMessages(sessionId, controller.signal);
        if (alive) setMessages(history.items);
      } catch (e) {
        if (alive && !controller.signal.aborted) setErr(String(e));
      }
      if (!alive) return;
      // 进行中的回合：从 0-0 补发历史帧，再续推增量。子 session 有自己的 turn stream，
      // 与主对话互不干扰——不需要 chatLiveBus，也就不会重复 ingest。
      try {
        const active = await getActiveTurn(sessionId);
        if (!alive) return;
        const turnId = active.turn_id;
        if (!turnId) return;
        setRunning(true);
        const res = await openTurnEventStream(sessionId, turnId, controller.signal);
        await readSseFrames(res, (frame) => {
          if (!alive) return false;
          const action = decodeChatFrame(frame);
          if (action) {
            setMessages((prev) => applyChatMessageDelta(prev, action) ?? prev);
          }
          return frame.event !== 'done' && frame.event !== 'error';
        });
      } catch {
        // attach 失败退回历史消息，不打断面板展示
      } finally {
        if (alive) setRunning(false);
      }
    })();

    return () => {
      alive = false;
      controller.abort();
    };
  }, [sessionId]);

  return (
    <aside
      className="flex h-full w-[24rem] shrink-0 flex-col overflow-hidden border-l border-border bg-card"
      aria-label={tr('子代理会话', 'Sub-agent session')}
    >
      <div className="flex items-center justify-between gap-2 border-b border-border px-3 py-2.5">
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[12.5px] font-semibold text-text">
            {member.role}
            {running && <span className="ml-2 text-[11px] font-normal text-accent">{tr('运行中', 'Running')}</span>}
          </span>
          <span className="block truncate text-[11px] text-text-faint" title={member.task}>
            {member.task}
          </span>
        </span>
        <button
          type="button"
          onClick={onClose}
          aria-label={tr('关闭子代理面板', 'Close sub-agent panel')}
          className="rounded p-1 text-text-muted transition-colors hover:bg-zinc-500/10 hover:text-text"
        >
          <X size={14} />
        </button>
      </div>

      {err && <div className="mx-3 my-2 text-[11px] text-danger">{err}</div>}

      <div className="flex-1 space-y-3 overflow-y-auto px-3 py-3">
        {messages.length === 0 && !running ? (
          <div className="text-center text-sm text-text-faint">
            {tr('子代理尚未产出内容。', 'No output from this sub-agent yet.')}
          </div>
        ) : (
          messages.map((m) => (
            <MessageBubble key={m.id} message={m} sessionId={sessionId} actionsDisabled />
          ))
        )}
      </div>
    </aside>
  );
}
