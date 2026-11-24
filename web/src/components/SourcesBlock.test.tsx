// SourcesBlock 测试 — 回答末尾引用列表的渲染与角标锚点。
// 抽取逻辑已移到后端落库器，由后端测试覆盖；这里只测前端展示契约。
import { cleanup, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { SourceList, sourceAnchor } from './SourcesBlock';
import type { SourceItem } from '@/api/chat';
import { setLocale } from '@/i18n/locale';

afterEach(() => {
  cleanup();
  setLocale('zh-CN');
  vi.restoreAllMocks();
});

const sources: SourceItem[] = [
  {
    key: 'knowledge|/knowledge?doc=doc-1|1',
    kind: 'knowledge',
    title: '雷达校准手册',
    href: '/knowledge?doc=doc-1',
    path: '运维/手册',
    excerpt: '校准前先对雷达做零点漂移检查。',
    chunkIndex: 1,
    score: 0.031,
  },
  {
    key: 'knowledge|/knowledge?doc=doc-2|0',
    kind: 'knowledge',
    title: '值班 SOP',
    href: '/knowledge?doc=doc-2',
    chunkIndex: 0,
  },
];

describe('sourceAnchor', () => {
  it('角标序号与列表项 id 一一对应', () => {
    expect(sourceAnchor(1)).toBe('cite-source-1');
    expect(sourceAnchor(2)).toBe('cite-source-2');
  });
});

describe('SourceList', () => {
  it('按序号渲染标题链接与块序号，不展示知识正文摘录', () => {
    render(<SourceList sources={sources} />);

    const region = screen.getByRole('region', { name: '引用来源' });
    expect(within(region).getByText('[1]')).toBeInTheDocument();
    expect(within(region).getByText('[2]')).toBeInTheDocument();
    expect(within(region).getByRole('link', { name: '雷达校准手册' })).toHaveAttribute('href', '/knowledge?doc=doc-1');
    expect(within(region).getByText('第 2 块')).toBeInTheDocument();
    // 正文摘录不再在引用列表里罗列
    expect(within(region).queryByText('校准前先对雷达做零点漂移检查。')).not.toBeInTheDocument();
  });

  it('每条带角标锚点 id，供正文 [n] 点击定位', () => {
    render(<SourceList sources={sources} />);
    expect(document.getElementById('cite-source-1')).toBeInTheDocument();
    expect(document.getElementById('cite-source-2')).toBeInTheDocument();
  });

  it('暂无来源时不渲染空区块', () => {
    const { container } = render(<SourceList sources={[]} />);
    expect(container).toBeEmptyDOMElement();
  });
});
