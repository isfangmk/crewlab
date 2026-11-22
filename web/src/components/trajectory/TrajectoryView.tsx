/**
 * 运行轨迹视图：deepseek 风格三件套容器。
 * 工具条（计数 / 清除选中）+ Overview 时间轴 + 事件账本 + 检查器。
 */
import { useMemo, useState } from 'react';
import { useI18n } from '@/i18n/locale';
import { TrajectoryTimeline } from './TrajectoryTimeline';
import { TrajectoryLedger } from './TrajectoryLedger';
import { TrajectoryInspector } from './TrajectoryInspector';
import {
  buildTimelineBars,
  groupByTurns,
  type TrajectoryEvent,
} from './trajectoryTypes';

type Props = {
  events: TrajectoryEvent[];
};

export function TrajectoryView({ events }: Props) {
  const { tr: t } = useI18n();
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [query, setQuery] = useState('');

  const turns = useMemo(() => groupByTurns(events), [events]);
  const bars = useMemo(() => buildTimelineBars(events), [events]);
  const selected = useMemo(
    () => events.find((e) => e.key === selectedKey),
    [events, selectedKey],
  );

  const toolCount = events.filter((e) => e.type === 'tool').length;

  return (
    <div className="traj-view">
      <div className="traj-toolbar">
        <input
          className="traj-search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={t('搜索事件 / 工具…', 'Search events / tools…')}
          aria-label={t('搜索事件', 'Search events')}
        />
        <span className="traj-stat">
          {turns.length} {t('轮', 'rounds')} · {events.length} {t('事件', 'events')} · {toolCount} {t('工具', 'tools')}
        </span>
        <div className="traj-toolbar-spacer" />
        {selected && (
          <button type="button" className="traj-chip" onClick={() => setSelectedKey(null)}>
            {t('清除选中', 'Clear selection')}
          </button>
        )}
      </div>
      <div className="traj-main">
        <div className="traj-center">
          <TrajectoryTimeline
            bars={bars}
            onSelect={setSelectedKey}
          />
          <TrajectoryLedger
            turns={turns}
            selectedKey={selectedKey}
            query={query}
            onSelect={(e) => setSelectedKey(e.key)}
            t={t}
          />
        </div>
        <TrajectoryInspector
          event={selected}
          onClose={() => setSelectedKey(null)}
          t={t}
        />
      </div>
    </div>
  );
}
