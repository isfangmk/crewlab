/**
 * 检查器侧栏：展示选中事件的详情 / 输入输出 / 原始数据三页。
 * 三页签与原型一致；token 与耗时放这里，不进主账本。
 */
import { useEffect, useState } from 'react';
import type { TrajectoryEvent } from './trajectoryTypes';
import { kindLabel } from './trajectoryTypes';

type Props = {
  event?: TrajectoryEvent;
  onClose: () => void;
  t: (zh: string, en: string) => string;
};

type Tab = 'detail' | 'io' | 'raw';

function stringify(value: unknown): string {
  if (value == null) return '';
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function TrajectoryInspector({ event, onClose, t }: Props) {
  const [tab, setTab] = useState<Tab>('detail');
  // 换事件时回到详情，避免停留在该事件没有的页签上。
  useEffect(() => setTab('detail'), [event?.key]);

  if (!event) {
    return (
      <aside className="traj-inspector">
        <div className="traj-insp-empty">{t('选择一条事件查看详情', 'Select an event to inspect')}</div>
      </aside>
    );
  }

  const hasIO = event.input != null || event.output != null;
  const tabs: { key: Tab; label: string }[] = [
    { key: 'detail', label: t('详情', 'Details') },
    { key: 'io', label: t('输入/输出', 'Input / Output') },
    { key: 'raw', label: t('原始', 'Raw') },
  ];

  return (
    <aside className="traj-inspector">
      <div className="traj-insp-head">
        <div className="traj-insp-title">
          <span className={`traj-badge traj-badge-${event.type}`}>{kindLabel(event)}</span>
          <span className="traj-insp-title-text">{event.text || event.title || event.name || event.type}</span>
          <button type="button" className="traj-insp-close" onClick={onClose} aria-label={t('关闭', 'Close')}>
            ×
          </button>
        </div>
        <div className="traj-insp-id">
          {event.id}
          {event.durationMs != null ? ` · ${event.durationMs}ms` : ''}
          {event.messageId ? ` · ${event.messageId}` : ''}
        </div>
      </div>
      <div className="traj-insp-tabs" role="tablist">
        {tabs.map((item) => (
          <button
            type="button"
            role="tab"
            key={item.key}
            aria-selected={tab === item.key}
            className={`traj-insp-tab${tab === item.key ? ' active' : ''}`}
            onClick={() => setTab(item.key)}
          >
            {item.label}
          </button>
        ))}
      </div>
      <div className="traj-insp-body">
        {tab === 'detail' && (
          <div className="traj-kv">
            <div className="traj-kv-k">{t('类型', 'Type')}</div>
            <div className="traj-kv-v">{event.type}</div>
            {event.status && (
              <>
                <div className="traj-kv-k">{t('状态', 'Status')}</div>
                <div className="traj-kv-v">{event.status}</div>
              </>
            )}
            {event.name && (
              <>
                <div className="traj-kv-k">{t('名称', 'Name')}</div>
                <div className="traj-kv-v">{event.name}</div>
              </>
            )}
            {event.durationMs != null && (
              <>
                <div className="traj-kv-k">{t('耗时', 'Duration')}</div>
                <div className="traj-kv-v traj-mono">{event.durationMs}ms</div>
              </>
            )}
            {event.startedAt && (
              <>
                <div className="traj-kv-k">{t('开始', 'Started')}</div>
                <div className="traj-kv-v traj-mono">{event.startedAt}</div>
              </>
            )}
            {event.endedAt && (
              <>
                <div className="traj-kv-k">{t('结束', 'Ended')}</div>
                <div className="traj-kv-v traj-mono">{event.endedAt}</div>
              </>
            )}
            {event.messageId && (
              <>
                <div className="traj-kv-k">{t('消息', 'Message')}</div>
                <div className="traj-kv-v traj-mono">{event.messageId}</div>
              </>
            )}
          </div>
        )}
        {tab === 'io' && (
          hasIO ? (
            <>
              {event.input != null && (
                <>
                  <div className="traj-inp-label">Input</div>
                  <pre className="traj-pre">{stringify(event.input)}</pre>
                </>
              )}
              {event.output != null && (
                <>
                  <div className="traj-inp-label">Output</div>
                  <pre className="traj-pre">{stringify(event.output)}</pre>
                </>
              )}
            </>
          ) : (
            <div className="traj-insp-hint">{t('该事件无输入输出数据', 'No input/output for this event')}</div>
          )
        )}
        {tab === 'raw' && <pre className="traj-pre">{stringify(event.raw ?? event)}</pre>}
      </div>
    </aside>
  );
}
