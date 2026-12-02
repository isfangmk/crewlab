// 第二标签页 attach 进行中回合：连该回合的事件流，把帧整帧转成 chatLiveBus 事件，
// 让已打开的 ChatThread 复用同一套 decode→ingest 管道，无需在页面里重复构造 callbacks。
//
// 为什么整帧透传：此前挑字段 relay 丢掉 user_message / artifact_inline / elapsed_ms /
// done 权威快照，导致 attach 页的 user 只靠 seed 产生第二个轮次、耗时为空、图表不内联。
// 统一转发原始帧，由 ChatThread 的 decodeChatFrame 一处解码，根治丢帧。
//
// 为什么独立模块：chat.ts 只做纯 API，chatLiveBus 做浏览器内广播；这里把两者单向串起来，
// 避免 chat.ts ↔ chatLiveBus 的循环依赖（chatLiveBus 已 import type chat.ts）。

import { getActiveTurn, openTurnEventStream } from '@/api/chat';
import { readSseFrames } from '@/api/sse';
import { emitChatLive, requestChatRefetch } from '@/lib/chatLiveBus';

/** 打开会话时调用：若有进行中回合，attach 并续流；返回是否真的 attach 上。
 *  knownTurnId 由 turn_started 通知给出：插话/排队触发的新回合不必再靠 getActiveTurn 猜，
 *  也避免旧回合刚 done、新回合未登记时 active-turn 拿到空而错过。 */
export async function attachActiveTurn(
  sessionId: string | number,
  signal?: AbortSignal,
  knownTurnId?: string,
): Promise<boolean> {
  let turnId: string | null = knownTurnId ?? null;
  if (!turnId) {
    try {
      turnId = (await getActiveTurn(sessionId)).turn_id;
    } catch {
      // 查询失败不阻塞页面：最坏退回轮询补齐已落库内容
      return false;
    }
  }
  if (!turnId) return false;

  // attach 的回合不是本标签发起的：置 busy 让发送按钮切到「排队」态。
  // 否则用户输入时按空闲直接发 messages/stream，被后端以「已有进行中回合」409 拒绝。
  emitChatLive({ type: 'busy', busy: true, sessionId: String(sessionId) });
  try {
    const res = await openTurnEventStream(sessionId, turnId, signal);
    await readSseFrames(res, (frame) => {
      // 整帧透传，字段一个不丢；done/error 之后额外发 turn_done 让页面收口 UI。
      emitChatLive({ type: 'turn_frame', frame });
      if (frame.event === 'done' || frame.event === 'error') {
        // done/error 帧已作为 turn_frame 交给 onLive 的 reducer 收口（清 pending /
        // 合 interrupted）；这里只触发 refetch 把落库最终态的 stats/sources 补齐。
        requestChatRefetch();
        return false; // 停止读取，释放连接
      }
      return true;
    });
    return true;
  } finally {
    // done/error、流断开、切会话 abort 都在此清 busy，避免发送按钮卡在排队态。
    emitChatLive({ type: 'busy', busy: false, sessionId: String(sessionId) });
  }
}
