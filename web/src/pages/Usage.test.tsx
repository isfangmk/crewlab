// 用量看板测试 — token 用量口径与软限额链路：
//   1. 总 tokens 与明细按日/模型/助理展示
//   2. 今日 token 触达软限额时出警告横幅（只提醒不拦截）
//   3. 模型筛选透传进请求；admin 可保存软限额
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import UsagePage from './Usage';
import { server } from '@/test/msw-server';

vi.mock('@/store/auth', () => ({
  useAuth: Object.assign(
    <T,>(selector: (s: { role: string }) => T): T => selector({ role: 'admin' }),
    { getState: () => ({ logout: () => {} }) },
  ),
  getToken: () => null,
}));
vi.mock('@/store/me', () => ({
  usePermissions: () => ({ isAdmin: true, canMutate: true, role: 'admin' }),
}));
vi.mock('@/components/ChartCanvas', () => ({
  ChartCanvas: () => null,
  CHART_HEIGHT_CLASS: 'h-[18rem]',
}));

const summaryURL = '/api/v1/usage/summary';
const limitURL = '/api/v1/system-settings/usage/daily_token_soft_limit';

function makeSummary(overrides: Record<string, unknown> = {}) {
  return {
    stats: {
      turns: 3,
      prompt_tokens: 4_000_000,
      completion_tokens: 2_000_000,
      total_tokens: 6_000_000,
      duration_avg_ms: 1234,
    },
    by_day: [
      {
        key: '2026-11-15',
        turns: 3,
        prompt_tokens: 4_000_000,
        completion_tokens: 2_000_000,
        total_tokens: 6_000_000,
        duration_avg_ms: 1234,
      },
    ],
    by_model: [
      {
        key: 'model-a',
        turns: 2,
        prompt_tokens: 3_000_000,
        completion_tokens: 1_000_000,
        total_tokens: 4_000_000,
        duration_avg_ms: 1000,
      },
      {
        key: 'model-b',
        turns: 1,
        prompt_tokens: 1_000_000,
        completion_tokens: 1_000_000,
        total_tokens: 2_000_000,
        duration_avg_ms: 1500,
      },
    ],
    by_agent: [
      {
        key: 'agent-x',
        turns: 3,
        prompt_tokens: 4_000_000,
        completion_tokens: 2_000_000,
        total_tokens: 6_000_000,
        duration_avg_ms: 1234,
      },
    ],
    facets: { models: ['model-a', 'model-b'], agents: ['agent-x'], channels: [''] },
    soft_limit_tokens: 5000,
    today_tokens: 6_000_000,
    ...overrides,
  };
}

describe('UsagePage', () => {
  beforeEach(() => {
    localStorage.setItem('ongrid-locale', 'zh-CN');
  });

  it('展示总 tokens 与按模型明细', async () => {
    server.use(http.get(summaryURL, () => HttpResponse.json(makeSummary())));
    render(<UsagePage />);

    expect((await screen.findAllByText('总 tokens')).length).toBeGreaterThan(0);
    expect(screen.getAllByText('6,000,000').length).toBeGreaterThan(0);
    expect(screen.getByText('按模型')).toBeInTheDocument();
  });

  it('今日 token 触达软限额时出警告横幅', async () => {
    server.use(
      http.get(summaryURL, () =>
        HttpResponse.json(makeSummary({ soft_limit_tokens: 5000, today_tokens: 6_000_000 })),
      ),
    );
    render(<UsagePage />);

    expect(await screen.findByText(/今日 token 已达软限额/)).toBeInTheDocument();
  });

  it('模型筛选透传；admin 保存软限额', async () => {
    const user = userEvent.setup();
    const calls: string[] = [];
    const puts: { url: string; body: unknown }[] = [];
    server.use(
      http.get(summaryURL, ({ request }) => {
        calls.push(request.url);
        return HttpResponse.json(makeSummary());
      }),
      http.put(limitURL, async ({ request }) => {
        puts.push({ url: request.url, body: await request.json() });
        return HttpResponse.json({ category: 'usage', key: 'daily_token_soft_limit', value: '8000', sensitive: false });
      }),
    );
    render(<UsagePage />);

    await screen.findAllByText('总 tokens');
    await user.click(screen.getByRole('combobox', { name: '模型' }));
    await user.click(await screen.findByRole('option', { name: 'model-a' }));
    await waitFor(() => expect(calls.length).toBeGreaterThanOrEqual(2));
    expect(new URL(calls[calls.length - 1]).searchParams.get('model')).toBe('model-a');

    const limit = screen.getByRole('spinbutton', { name: '日 token 软限额' });
    await user.clear(limit);
    await user.type(limit, '8000');
    await user.click(screen.getByRole('button', { name: '保存限额' }));
    await waitFor(() => expect(puts.length).toBe(1));
    expect(puts[0].url).toContain('/system-settings/usage/daily_token_soft_limit');
    expect(puts[0].body).toEqual({ value: '8000' });
  });
});
