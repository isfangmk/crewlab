// 协作胶囊状态文案测试：英文环境下状态必须用英文，不能残留硬编码中文。
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';

import { TaskCollaborationPills } from './TaskCollaborationPills';
import type { CollaborationMember, PlanItem } from '@/api/chat';
import { tr } from '@/i18n/locale';

const plan: PlanItem[] = [
  { key: 'a', title: 'Step A', status: 'todo', executor: '', seq: 1 },
  { key: 'b', title: 'Step B', status: 'done', executor: '', seq: 2 },
];

const members: CollaborationMember[] = [
  { role: 'researcher', session_id: 's1', task: 'Research', status: 'running' },
];

describe('TaskCollaborationPills 状态 i18n', () => {
  beforeEach(() => {
    localStorage.setItem('ongrid-locale', 'en-US');
  });

  it('英文环境下任务与成员状态标签均为英文', async () => {
    const user = userEvent.setup();
    render(
      <TaskCollaborationPills
        plan={plan}
        members={members}
        onOpenMember={() => {}}
        tr={tr}
      />,
    );

    // 英文环境下打开"任务"胶囊
    await user.click(screen.getByText('Plan'));
    expect(await screen.findByText('Not started')).toBeInTheDocument();
    expect(screen.getByText('Done')).toBeInTheDocument();

    // 打开"子代理"胶囊：running 状态必须是 Running
    await user.click(screen.getByText('Agents'));
    expect(await screen.findByText('Running')).toBeInTheDocument();
  });
});
