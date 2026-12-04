// 协作通知转发测试：通知总线的 collaboration_updated 必须原样转发成员快照，
// 同 role 多行（superseded + running）不能按 role 合并丢行。
import { renderHook, waitFor } from '@testing-library/react';
import { http } from 'msw';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useNotifications } from './useNotifications';
import { CHAT_LIVE_EVENT } from './chatLiveBus';
import { useAuth } from '@/store/auth';
import { server } from '@/test/msw-server';

function sseResponse(body: string): Response {
  return new Response(new TextEncoder().encode(body), {
    status: 200,
    headers: { 'content-type': 'text/event-stream' },
  });
}

describe('协作通知转发', () => {
  beforeEach(() => {
    localStorage.clear();
    useAuth.setState({ token: 'test-token', email: 'admin@local', role: 'admin' });
  });

  afterEach(() => {
    useAuth.setState({ token: null, email: null, role: null });
  });

  it('collaboration_updated → 转发成员快照到 chatLive，带 session_id 与 members', async () => {
    const members = [
      { role: 'researcher', session_id: 'sub-1', task: '调研', status: 'running' },
      { role: 'researcher', session_id: 'sub-2', task: '复核', status: 'superseded' },
    ];
    server.use(
      http.get('/api/v1/events', () =>
        sseResponse(
          `id: 12-0\nevent: collaboration_updated\ndata: ${JSON.stringify({ session_id: 's3', members })}\n\n`,
        ),
      ),
    );
    const onLive = vi.fn();
    window.addEventListener(CHAT_LIVE_EVENT, onLive);

    const { unmount } = renderHook(() => useNotifications());
    await waitFor(() => expect(onLive).toHaveBeenCalled());
    const detail = onLive.mock.calls
      .map((call) => (call[0] as CustomEvent).detail)
      .find((d: { type?: string }) => d?.type === 'collaboration_updated');
    expect(detail).toMatchObject({ type: 'collaboration_updated', sessionId: 's3' });
    // 完整成员快照（含同 role 多行）必须原样透传，不能按 role 合并丢行。
    expect(detail.members).toHaveLength(2);
    expect(detail.members[1].session_id).toBe('sub-2');

    unmount();
    window.removeEventListener(CHAT_LIVE_EVENT, onLive);
  });
});
