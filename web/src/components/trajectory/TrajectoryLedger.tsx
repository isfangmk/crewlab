/**
 * 事件账本：按轮次分组的两列表，左侧轮次竖轨 + 请求边界圆点 + kind 徽章。
 * 机器数据用等宽 + tabular-nums。
 */
import { useEffect, useRef } from 'react';
import type { TrajectoryEvent, TrajectoryTurn } from './trajectoryTypes';
import { formatDuration, kindLabel } from './trajectoryTypes';

type Props = {
  turns: TrajectoryTurn[];
  selectedKey?: string | null;
  query: string;
  onSelect: (e: TrajectoryEvent) => void;
  t: (zh: string, en: string) => string;
};

function highlight(text: string, q: string) {
  if (!q) return text;
  const i = text.toLowerCase().indexOf(q.toLowerCase());
  if (i < 0) return text;
  return (
    <>
      {text.slice(0, i)}
      <mark>{text.slice(i, i + q.length)}</mark>
      {text.slice(i + q.length)}
    </>
  );
}

export function TrajectoryLedger({ turns, selectedKey, query, onSelect, t }: Props) {
  const q = query.trim().toLowerCase();
  // 搜索真正过滤：只保留命中事件与含命中事件的轮次，空查询显示全部。
  const match = (e: TrajectoryEvent) =>
    !q || `${kindLabel(e)} ${e.text ?? ''} ${e.title ?? ''} ${e.name ?? ''}`.toLowerCase().includes(q);
  const visibleTurns = turns
    .map((turn) => ({ ...turn, events: turn.events.filter(match) }))
    .filter((turn) => turn.events.length > 0);
  // 新事件到达时自动滚到最新轮次（事件总数变化才触发，选行/折叠不打断）。
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const eventCount = turns.reduce((n, turn) => n + turn.events.length, 0);
  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [eventCount]);
  return (
    <div className="traj-ledger" ref={scrollRef}>
      <div className="traj-thead">
        <div className="traj-col-key">{t('事件', 'Event')}</div>
        <div className="traj-col-content">{t('内容', 'Content')}</div>
      </div>
      {visibleTurns.length === 0 && (
        <div className="traj-insp-hint" style={{ padding: 16 }}>
          {t('没有匹配的事件', 'No matching events')}
        </div>
      )}
      {visibleTurns.map((turn) => (
        <div
          className={`traj-turn${selectedKey && turn.events.some((e) => e.key === selectedKey) ? ' traj-turn-selected' : ''}`}
          key={turn.index}
        >
          <div className="traj-turn-start">{t('轮次', 'Round')} {turn.index + 1}</div>
          {turn.events.map((e) => {
            const label = kindLabel(e);
            const meta: string[] = [];
            if (e.durationMs != null) meta.push(formatDuration(e.durationMs));
            if (e.status === 'error' || e.type === 'error') meta.push('✕');
            else if (e.status === 'success') meta.push('✓');
            const text = e.text || e.title || e.name || '';
            return (
              <div
                className={`traj-row${selectedKey === e.key ? ' traj-row-selected' : ''}`}
                key={e.key}
                onClick={() => onSelect(e)}
                role="button"
                tabIndex={0}
                onKeyDown={(ev) => {
                  if (ev.key === 'Enter' || ev.key === ' ') onSelect(e);
                }}
              >
                <div className="traj-col-key">
                  <span className={`traj-badge traj-badge-${e.type}`}>{label}</span>
                </div>
                <div className="traj-col-content">
                  <span className="traj-content-text">{highlight(text, q)}</span>
                  {meta.length > 0 && <span className="traj-meta">{meta.join(' ')}</span>}
                </div>
              </div>
            );
          })}
        </div>
      ))}
    </div>
  );
}
