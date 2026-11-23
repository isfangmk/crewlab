/**
 * 检查器按需展开：仅在点击账本事件时挂载，未选中不占布局、不显示占位提示。
 * 用真实 TrajectoryView 发货架事件渲染，不 mock、不打桩执行缝。
 */
import { describe, expect, it } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { TrajectoryView } from './TrajectoryView';
import type { TrajectoryEvent } from './trajectoryTypes';

const events: TrajectoryEvent[] = [
  { key: 'user:u1', id: 'u1', ts: 0, type: 'user', text: '查看今天的告警' },
  { key: 'msg:t1', id: 't1', ts: 400, type: 'thinking', status: 'success', text: '先想想', durationMs: 1200 },
  { key: 'msg:a1', id: 'a1', ts: 800, type: 'assistant', status: 'success', text: '今天没有告警', durationMs: 600 },
];

describe('TrajectoryView 检查器按需展开', () => {
  it('初始无检查器、无占位提示；点击某事件后仅展开该事件详情；关闭后收起', () => {
    const { container } = render(<TrajectoryView events={events} />);

    // 未选中：检查器不挂载，占位提示不存在
    expect(container.querySelector('.traj-inspector')).toBeNull();
    expect(screen.queryByText('选择一条事件查看详情')).toBeNull();

    // 点击账本中一条事件行（匹配其文本内容）
    const row = screen.getByText('今天没有告警').closest('.traj-row');
    expect(row).not.toBeNull();
    fireEvent.click(row!);

    // 展开后：检查器出现，详情显示该事件文本
    const inspector = container.querySelector('.traj-inspector');
    expect(inspector).not.toBeNull();
    expect(inspector!.textContent).toContain('今天没有告警');

    // 关闭后：检查器再次收起
    const close = screen.getByRole('button', { name: '关闭' });
    fireEvent.click(close);
    expect(container.querySelector('.traj-inspector')).toBeNull();
  });
});
