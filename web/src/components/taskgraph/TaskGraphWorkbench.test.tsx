// 任务图工作台：拓扑分层、SSE 日志累积、节点重试/跳过、定位高亮。
// API 与 SSE 打桩，渲染/交互全真；vitest 环境 jsdom。

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const {
  listTaskGraphs,
  getTaskGraphDetail,
  subscribeGraphEvents,
  retryGraphNode,
  skipGraphNode,
} = vi.hoisted(() => ({
  listTaskGraphs: vi.fn(),
  getTaskGraphDetail: vi.fn(),
  subscribeGraphEvents: vi.fn(),
  retryGraphNode: vi.fn(),
  skipGraphNode: vi.fn(),
}));

vi.mock('@/api/taskGraph', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/taskGraph')>()),
  listTaskGraphs,
  getTaskGraphDetail,
  subscribeGraphEvents,
  retryGraphNode,
  skipGraphNode,
}));
vi.mock('@/store/auth', () => ({ getToken: () => null }));
vi.mock('@/store/me', () => ({ usePermissions: () => ({ can: () => true, role: 'admin' }) }));

import { TaskGraphWorkbench } from './TaskGraphWorkbench';
import { emitChatLive } from '@/lib/chatLiveBus';

const node = (uid: string, local: string, status: string, deps: string[] = [], extra: Record<string, unknown> = {}) => ({
  node_uid: uid, local_id: local, depends_on: deps, order_index: 0, name: local, target: local,
  instruction: '', tools: [], skills: [], agent_id: '', status, attempt: 1, summary: '', findings: [], tool_trace: [],
  log_text: '', usage: {}, error: '', duration_ms: 0, started_at: null, finished_at: null, ...extra,
});

const graph = {
  id: 1, graph_uid: 'g-1', session_id: 's-1', card_message_id: '', title: '混合排查', question: '验证',
  status: 'running', config: {},
  stats: { total: 3, succeeded: 1, failed: 1, skipped: 0, stopped: 0, running: 1, pending: 0, tool_calls: 2 },
  used_tokens: 1500,
  nodes: [node('n-a', 'A', 'succeeded'), node('n-b', 'B', 'failed', [], { error: '查询失败' }), node('n-c', 'C', 'running', ['A', 'B'])],
  findings: [], error: '', duration_ms: 0, created_by: 1, created_at: null, started_at: null, finished_at: null,
};

beforeEach(() => {
  vi.clearAllMocks();
  listTaskGraphs.mockResolvedValue({ items: [graph], total: 1 });
  getTaskGraphDetail.mockResolvedValue(graph);
  subscribeGraphEvents.mockResolvedValue(undefined);
  retryGraphNode.mockResolvedValue({ node_uid: 'n-b', status: 'pending', attempt: 2 });
  skipGraphNode.mockResolvedValue({ node_uid: 'n-b', status: 'skipped' });
});

describe('TaskGraphWorkbench', () => {
  it('渲染拓扑节点与统计，点失败节点进入聚焦页看错误', async () => {
    const user = userEvent.setup();
    render(<TaskGraphWorkbench sessionId="s-1" onClose={() => {}} />);
    expect(await screen.findAllByText('A')).toBeTruthy();
    expect(screen.getAllByText('C')).toBeTruthy();
    expect(screen.getByText(/进度/)).toBeTruthy();
    // 点击失败节点 B → 聚焦页展示错误与恢复按钮
    await user.click(screen.getByRole('button', { name: /查看 B 的实时过程/ }));
    expect(await screen.findByText('查询失败')).toBeTruthy();
    expect(screen.getByRole('button', { name: /重试此节点|Retry node/ })).toBeTruthy();
  });

  it('SSE node_tool 结构化展示工具调用参数与意图', async () => {
    subscribeGraphEvents.mockImplementation(async (_uid: string, onEvent: (e: unknown) => void) => {
      onEvent({
        event: 'node_tool', graph_uid: 'g-1', node_uid: 'n-c', name: 'C',
        phase: 'tool_call', call_id: 'call-1', tool: 'web_search', args: { query: '告警指标' },
        intent: '## 线索\n先查一下告警指标趋势', at: 1700000000,
      });
      await new Promise(() => {}); // 保持订阅打开
    });
    const user = userEvent.setup();
    render(
      <TaskGraphWorkbench
        sessionId="s-1"
        onClose={() => {}}
        locate={{ kind: 'node', nodeUid: 'n-c', seq: 1 }}
      />,
    );
    // 排查思路按 markdown 渲染：标题是元素，不裸显 ##；工具名作其下的动作行。
    await waitFor(() => expect(screen.getByText('web_search')).toBeTruthy());
    expect(screen.getByText(/排查过程/)).toBeTruthy();
    expect(screen.getByRole('heading', { name: '线索' })).toBeTruthy();
    expect(screen.getByText(/先查一下告警指标趋势/)).toBeTruthy();
    expect(screen.queryByText(/## 线索/)).toBeNull();
    // 参数默认折叠，展开后可见。
    await user.click(screen.getByRole('button', { name: /web_search/ }));
    expect(await screen.findByText(/"query": "告警指标"/)).toBeTruthy();
  });

  it('SSE node_tool 工具返回补全结果并保持一次调用一条', async () => {
    subscribeGraphEvents.mockImplementation(async (_uid: string, onEvent: (e: unknown) => void) => {
      onEvent({
        event: 'node_tool', graph_uid: 'g-1', node_uid: 'n-c', name: 'C',
        phase: 'tool_call', call_id: 'call-1', tool: 'query_metric',
        args: { metric: 'cpu' }, intent: '查询 CPU', at: 1700000000,
      });
      onEvent({
        event: 'node_tool', graph_uid: 'g-1', node_uid: 'n-c', name: 'C',
        phase: 'tool_result', call_id: 'call-1', tool: 'query_metric',
        response: 'cpu=72%', duration_ms: 420, at: 1700000001,
      });
      await new Promise(() => {});
    });
    render(
      <TaskGraphWorkbench
        sessionId="s-1"
        onClose={() => {}}
        locate={{ kind: 'node', nodeUid: 'n-c', seq: 1 }}
      />,
    );
    await waitFor(() => expect(screen.getByText('query_metric')).toBeTruthy());
    // 同一 callId 只渲染一条工具卡；完成后显示耗时。
    expect(screen.getAllByText('query_metric').length).toBe(1);
    expect(await screen.findByText(/420ms/)).toBeTruthy();
  });

  it('graph_updated 命中当前图时静默重拉快照', async () => {
    render(<TaskGraphWorkbench sessionId="s-1" onClose={() => {}} />);
    // 等首屏加载完成（Mermaid + 节点行都渲染出 A）
    await waitFor(() => expect(screen.getAllByText('A').length).toBeGreaterThan(0));
    const callsBefore = getTaskGraphDetail.mock.calls.length;
    emitChatLive({ type: 'graph_updated', graphUid: 'g-1' });
    await waitFor(() => expect(getTaskGraphDetail.mock.calls.length).toBeGreaterThan(callsBefore));
    // 不匹配的图不触发重拉
    const callsAfter = getTaskGraphDetail.mock.calls.length;
    emitChatLive({ type: 'graph_updated', graphUid: 'g-other' });
    await new Promise((r) => setTimeout(r, 30));
    expect(getTaskGraphDetail.mock.calls.length).toBe(callsAfter);
  });

  it('重试失败节点调用 API', async () => {
    const user = userEvent.setup();
    render(<TaskGraphWorkbench sessionId="s-1" onClose={() => {}} />);
    // 重试按钮在节点聚焦页里
    await user.click(await screen.findByRole('button', { name: /查看 B 的实时过程/ }));
    const retry = await screen.findByRole('button', { name: /重试此节点|Retry node/ });
    await user.click(retry);
    expect(retryGraphNode).toHaveBeenCalledWith('g-1', 'n-b');
  });
});
