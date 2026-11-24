// 多标签页续流：attachActiveTurn 把事件帧 relay 进 chatLiveBus，供已打开的
// ChatThread 复用 onLive 渲染；无进行中回合时不 attach。

import { beforeEach, describe, expect, it, vi } from 'vitest';

// getToken 返回空即可（测试环境无登录态，请求不带 auth 头，服务端由 msw/stub 接管）
vi.mock('@/store/auth', () => ({ getToken: () => '' }));

import { attachActiveTurn } from './chatTurnAttach';
import { CHAT_LIVE_EVENT, type ChatLiveDetail } from './chatLiveBus';

function jsonResponse(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'content-type': 'application/json' },
  });
}

function sseResponse(chunks: string[]): Response {
  const encoder = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
  return new Response(body, {
    status: 200,
    headers: { 'content-type': 'text/event-stream' },
  });
}

describe('attachActiveTurn', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('无进行中回合时不订阅，返回 false', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ turn_id: null }));
    vi.stubGlobal('fetch', fetchMock);
    const seen: ChatLiveDetail[] = [];
    const onLive = (ev: Event) => seen.push((ev as CustomEvent<ChatLiveDetail>).detail);
    window.addEventListener(CHAT_LIVE_EVENT, onLive);
    try {
      expect(await attachActiveTurn('s1')).toBe(false);
      // 只发了 active-turn 查询，没有连 events
      expect(fetchMock).toHaveBeenCalledTimes(1);
      // 没 attach 上就不能改 busy，否则发送按钮被误锁在排队态
      expect(seen.filter((d) => d.type === 'busy')).toHaveLength(0);
    } finally {
      window.removeEventListener(CHAT_LIVE_EVENT, onLive);
      vi.unstubAllGlobals();
    }
  });

  it('有进行中回合时整帧 relay 到 chatLiveBus（含 user_message 等所有帧）', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ turn_id: 't1' }))
      .mockResolvedValueOnce(
        sseResponse([
          'event: user_message\ndata: {"message_id":"u1","content":"hi"}\n\n',
          'event: assistant_delta\ndata: {"message_id":"m1","delta":"你好","partial":true,"elapsed_ms":42}\n\n',
          'event: done\ndata: {"session_id":"s1","iterations":1,"messages":[]}\n\n',
        ]),
      );
    vi.stubGlobal('fetch', fetchMock);

    const seen: ChatLiveDetail[] = [];
    const onLive = (ev: Event) => seen.push((ev as CustomEvent<ChatLiveDetail>).detail);
    window.addEventListener(CHAT_LIVE_EVENT, onLive);
    try {
      expect(await attachActiveTurn('s1')).toBe(true);
      expect(fetchMock).toHaveBeenCalledTimes(2);
      const urls = fetchMock.mock.calls.map((c) => String(c[0]));
      expect(urls[0]).toContain('/active-turn');
      expect(urls[1]).toContain('/events?turn_id=t1');

      // 整帧透传：user_message 不再丢失，delta 的 elapsed_ms 原样保留。
      const frames = seen.filter((d) => d.type === 'turn_frame');
      expect(frames).toHaveLength(3);
      const events = frames.map((d) => (d as Extract<ChatLiveDetail, { type: 'turn_frame' }>).frame.event);
      expect(events).toEqual(['user_message', 'assistant_delta', 'done']);
      const deltaFrame = (frames[1] as Extract<ChatLiveDetail, { type: 'turn_frame' }>).frame;
      expect(deltaFrame.data).toContain('"elapsed_ms":42');
      // done 经 turn_frame 交给 reducer 收口，不再额外发 turn_done（避免与审批路径的收口重复）
      expect(seen.filter((d) => d.type === 'turn_done')).toHaveLength(0);
      // attach 的回合非本标签发起：busy true 让发送走「排队」，done 后 false 放开
      const busy = seen.filter((d) => d.type === 'busy') as Extract<ChatLiveDetail, { type: 'busy' }>[];
      expect(busy.map((d) => d.busy)).toEqual([true, false]);
      // busy 带会话 id，切会话后旧 attach 的收口不会误锁/误解锁别的会话
      expect(busy.every((d) => d.sessionId === 's1')).toBe(true);
    } finally {
      window.removeEventListener(CHAT_LIVE_EVENT, onLive);
      vi.unstubAllGlobals();
    }
  });
});
