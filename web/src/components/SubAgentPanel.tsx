// 右侧子代理会话面板：与主对话同款渲染（MessageBubble）。
// 数据是真正的 chat session：先拉落库历史，再 attach 进行中的回合续流。
import { useEffect, useRef, useState } from 'react';
import {
  getMessages,
  getActiveTurn,
  openTurnEventStream,
  decodeChatFrame,
  stopSession,
  type ChatMessage,
  type CollaborationMember,
} from '@/api/chat';
import { readSseFrames } from '@/api/sse';
import { applyChatMessageDelta } from '@/lib/chatMessageDelta';
import { MessageBubble } from '@/components/MessageBubble';
import { Square, X } from 'lucide-react';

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
  const scrollerRef = useRef<HTMLDivElement | null>(null);
  // 与主对话一致：用户上翻时不抢滚动，回到底部附近恢复吸底。
  const stickToBottomRef = useRef(true);

  useEffect(() => {
    if (!sessionId || sessionId === 'pending') return;
    stickToBottomRef.current = true;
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

  useEffect(() => {
    const el = scrollerRef.current;
    if (el && stickToBottomRef.current) el.scrollTop = el.scrollHeight;
  }, [messages]);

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
        {member.status === 'running' && sessionId && sessionId !== 'pending' && (
          <button
            type="button"
            onClick={() => {
              void stopSession(sessionId).catch(() => {});
            }}
            aria-label={tr('停止该子代理', 'Stop this sub-agent')}
            title={tr('停止该子代理', 'Stop this sub-agent')}
            className="rounded p-1 text-text-faint transition-colors hover:bg-danger/10 hover:text-danger"
          >
            <Square size={13} />
          </button>
        )}
        <button
          type="button"
          onClick={onClose}
          aria-label={tr('关闭子代理面板', 'Close sub-agent panel')}
          className="rounded p-1 text-text-muted transition-colors hover:bg-zinc-500/10 hover:text-text"
        >
          <X size={14} />
        </button>
      </div>

      {/* 失败/停止时给出原因（done 的完整内容由消息列表呈现，不重复展示 result）。 */}
      {(member.status === 'failed' || member.status === 'stopped') && (
        <div className="mx-3 mt-2 rounded-md border border-warn/25 bg-warn/[0.06] px-2.5 py-1.5 text-[11px] leading-4 text-warn">
          {member.status === 'stopped'
            ? tr(
                `已停止${member.stop_reason ? `（${member.stop_reason}）` : ''}`,
                `Stopped${member.stop_reason ? ` (${member.stop_reason})` : ''}`,
              )
            : tr(`执行失败：${member.error || '未知错误'}`, `Failed: ${member.error || 'unknown error'}`)}
        </div>
      )}

      {err && <div className="mx-3 my-2 text-[11px] text-danger">{err}</div>}

      <div
        ref={scrollerRef}
        onScroll={() => {
          const el = scrollerRef.current;
          if (!el) return;
          stickToBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight <= 120;
        }}
        className="flex-1 space-y-3 overflow-y-auto px-3 py-3"
      >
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
