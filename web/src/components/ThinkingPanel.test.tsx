/** 思考面板耗时文案测试：真实时长用后端值、无值保留 fallback、流式显示思考中。 */
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { ThinkingPanel } from './ThinkingPanel';
import type { ChatMessage } from '@/api/chat';
import { setLocale } from '@/i18n/locale';

const thinking = (over: Partial<ChatMessage> = {}): ChatMessage => ({
  id: 'm1',
  role: 'assistant',
  kind: 'thinking',
  content: '让我先想想',
  ...over,
});

afterEach(() => {
  cleanup();
  setLocale('zh-CN');
});

describe('ThinkingPanel 思考耗时文案', () => {
  it('有真实时长（秒级）显示精确秒数，不用已思考片刻', () => {
    setLocale('zh-CN');
    render(<ThinkingPanel message={thinking()} thinkingDurationMs={3200} />);
    expect(screen.getByRole('button').getAttribute('aria-label')).toBe('思考了 3.2 秒');
    expect(screen.queryByText('已思考片刻')).toBeNull();
  });

  it('毫秒级时长显示毫秒，0 也是真实值不丢', () => {
    setLocale('zh-CN');
    const { unmount } = render(<ThinkingPanel message={thinking()} thinkingDurationMs={420} />);
    expect(screen.getByRole('button').getAttribute('aria-label')).toBe('思考了 420 毫秒');
    unmount();
    render(<ThinkingPanel message={thinking()} thinkingDurationMs={0} />);
    expect(screen.getByRole('button').getAttribute('aria-label')).toBe('思考了 0 毫秒');
  });

  it('无时长数据保留 fallback，不推算假精确值', () => {
    setLocale('zh-CN');
    render(<ThinkingPanel message={thinking()} />);
    expect(screen.getByRole('button').getAttribute('aria-label')).toBe('已思考片刻');
  });

  it('流式进行中显示思考中', () => {
    setLocale('zh-CN');
    render(<ThinkingPanel message={thinking({ pending: true })} thinkingDurationMs={1000} />);
    expect(screen.getByRole('button').getAttribute('aria-label')).toBe('思考中…');
  });

  it('英文文案随 locale 切换', () => {
    setLocale('en-US');
    render(<ThinkingPanel message={thinking()} thinkingDurationMs={3200} />);
    expect(screen.getByRole('button').getAttribute('aria-label')).toBe('Thought for 3.2 seconds');
  });
});
