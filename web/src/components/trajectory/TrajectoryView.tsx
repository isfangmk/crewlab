/**
 * 运行轨迹视图：deepseek 风格三件套容器。
 * 筛选栏（文本搜索 + 状态 / 时间范围筛选，沿用会话列表规范）+ Overview 时间轴 + 事件账本 + 检查器。
 */
import { useMemo, useState } from 'react';
import { useI18n } from '@/i18n/locale';
import { FilterBar, FilterPill, Input, SearchInput, Select } from '@/components/ui';
import { TrajectoryTimeline } from './TrajectoryTimeline';
import { TrajectoryLedger } from './TrajectoryLedger';
import { TrajectoryInspector } from './TrajectoryInspector';
import {
  buildTimelineBars,
  EMPTY_TRAJECTORY_FILTER,
  filterTurns,
  groupByTurns,
  type TrajectoryEvent,
  type TrajectoryFilter,
  type TrajectoryStatus,
  type TrajectoryTimePreset,
} from './trajectoryTypes';

type Props = {
  events: TrajectoryEvent[];
};

export function TrajectoryView({ events }: Props) {
  const { tr: t } = useI18n();
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  // 三个筛选项彼此独立，与会话列表一致：搜索框只管文本，状态/时间走各自控件。
  const [filter, setFilter] = useState<TrajectoryFilter>(EMPTY_TRAJECTORY_FILTER);

  const turns = useMemo(() => groupByTurns(events), [events]);
  // 筛选只做一次：账本与顶部统计共用同一份结果，避免统计与展示不一致。
  const visibleTurns = useMemo(() => filterTurns(turns, filter), [turns, filter]);
  const bars = useMemo(() => buildTimelineBars(events), [events]);
  const selected = useMemo(
    () => events.find((e) => e.key === selectedKey),
    [events, selectedKey],
  );

  const filteredEvents = visibleTurns.flatMap((turn) => turn.events);
  const toolCount = filteredEvents.filter((e) => e.type === 'tool').length;
  const timeOptions: { value: string; label: string }[] = [
    { value: 'all', label: t('全部时间', 'All time') },
    { value: 'today', label: t('今天', 'Today') },
    { value: '7d', label: t('近 7 天', 'Last 7 days') },
    { value: '30d', label: t('近 30 天', 'Last 30 days') },
    { value: 'custom', label: t('自定义范围', 'Custom range') },
  ];
  const statusOptions: { value: string; label: string }[] = [
    { value: '', label: t('全部状态', 'All statuses') },
    { value: 'success', label: t('成功', 'Success') },
    { value: 'error', label: t('错误', 'Error') },
    { value: 'timeout', label: t('超时', 'Timeout') },
    { value: 'running', label: t('进行中', 'Running') },
    { value: 'pending', label: t('待处理', 'Pending') },
  ];

  return (
    <div className="traj-view">
      <FilterBar
        className="mx-4 mt-2"
        footer={
          filter.timePreset === 'custom' ? (
            <>
              <Input
                type="datetime-local"
                aria-label={t('开始时间', 'Start')}
                value={filter.from}
                onChange={(e) => setFilter((f) => ({ ...f, from: e.target.value }))}
                className="h-8 w-[12.5rem] text-[12px]"
              />
              <span aria-hidden className="text-[11px] text-zinc-600">→</span>
              <Input
                type="datetime-local"
                aria-label={t('结束时间', 'End')}
                value={filter.to}
                onChange={(e) => setFilter((f) => ({ ...f, to: e.target.value }))}
                className="h-8 w-[12.5rem] text-[12px]"
              />
            </>
          ) : undefined
        }
      >
        <SearchInput
          value={filter.text}
          onChange={(text) => setFilter((f) => ({ ...f, text }))}
          placeholder={t('搜索事件 / 工具 / 内容…', 'Search events / tools / content…')}
          ariaLabel={t('搜索事件', 'Search events')}
          className="w-[18rem] shrink-0"
        />
        <FilterPill
          label={t('状态', 'Status')}
          active={filter.status !== ''}
          onClear={() => setFilter((f) => ({ ...f, status: '' }))}
          width="w-[8rem]"
        >
          <Select
            aria-label={t('状态', 'Status')}
            value={filter.status}
            onValueChange={(v) => setFilter((f) => ({ ...f, status: v as TrajectoryStatus | '' }))}
            options={statusOptions}
            variant="ghost"
            className="h-7 min-w-0 border-0 bg-transparent px-0 text-[12px] shadow-none"
          />
        </FilterPill>
        <FilterPill
          label={t('时间范围', 'Time range')}
          active={filter.timePreset !== 'all'}
          onClear={() => setFilter((f) => ({ ...f, timePreset: 'all', from: '', to: '' }))}
          width="w-[11rem]"
        >
          <Select
            aria-label={t('时间范围', 'Time range')}
            value={filter.timePreset}
            onValueChange={(v) => setFilter((f) => ({ ...f, timePreset: v as TrajectoryTimePreset }))}
            options={timeOptions}
            variant="ghost"
            className="h-7 min-w-0 border-0 bg-transparent px-0 text-[12px] shadow-none"
          />
        </FilterPill>
        <span className="ml-auto text-[11px] tabular-nums text-zinc-500">
          {visibleTurns.length} {t('轮', 'rounds')} · {filteredEvents.length} {t('事件', 'events')} · {toolCount} {t('工具', 'tools')}
        </span>
        {selected && (
          <button type="button" className="traj-chip" onClick={() => setSelectedKey(null)}>
            {t('清除选中', 'Clear selection')}
          </button>
        )}
      </FilterBar>
      <div className="traj-main">
        <div className="traj-center">
          <TrajectoryTimeline
            bars={bars}
            onSelect={setSelectedKey}
          />
          <TrajectoryLedger
            turns={visibleTurns}
            filter={filter}
            selectedKey={selectedKey}
            onSelect={(e) => setSelectedKey(e.key)}
            t={t}
          />
        </div>
        {/* 检查器只在选中事件时挂载：未选中不占布局、不显示占位提示。 */}
        {selected && (
          <TrajectoryInspector
            event={selected}
            onClose={() => setSelectedKey(null)}
            t={t}
          />
        )}
      </div>
    </div>
  );
}
