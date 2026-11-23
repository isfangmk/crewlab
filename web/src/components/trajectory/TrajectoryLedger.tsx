/**
 * 事件账本：按轮次分组的表格，左侧轮次竖轨 + 请求边界圆点 + kind 徽章，
 * 右侧三列机器数据：发生时间 / 耗时 / 状态。数字用 tabular-nums 对齐，字体沿用全站 sans。
 */
import { useEffect, useRef } from 'react';
import type { TrajectoryEvent, TrajectoryFilter, TrajectoryTurn } from './trajectoryTypes';
import { formatDuration, formatTimestamp, kindLabel, statusLabel, statusOf } from './trajectoryTypes';

type Props = {
  /** 已按筛选条件过滤后的轮次（由 View 统一派生，统计与账本共用同一份）。 */
  turns: TrajectoryTurn[];
  /** 当前筛选：仅用于搜索词高亮；过滤本身已由 View 完成。 */
  filter: TrajectoryFilter;
  selectedKey?: string | null;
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

export function TrajectoryLedger({ turns, filter, selectedKey, onSelect, t }: Props) {
  // turns 已是 View 按筛选条件派生的结果；这里只负责渲染。
  const visibleTurns = turns;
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
        <div className="traj-col-time">{t('发生时间', 'Time')}</div>
        <div className="traj-col-dur">{t('耗时', 'Duration')}</div>
        <div className="traj-col-status">{t('状态', 'Status')}</div>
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
            const status = statusOf(e);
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
                  <span className="traj-content-text">{highlight(text, filter.text)}</span>
                </div>
                <div className="traj-col-time traj-nums">{formatTimestamp(e)}</div>
                <div className="traj-col-dur traj-nums">{formatDuration(e.durationMs)}</div>
                <div className={`traj-col-status${status ? ` traj-status-${status}` : ''}`}>
                  {status ? statusLabel(status, t) : ''}
                </div>
              </div>
            );
          })}
        </div>
      ))}
    </div>
  );
}
