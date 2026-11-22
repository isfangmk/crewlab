/**
 * Overview 三轨时间轴：Input / Model / Tools。
 * 纯展示组件，条的位置由 buildTimelineBars 算好；点击条定位到对应事件。
 */
import type { TimelineBar, TrajectoryTrack } from './trajectoryTypes';

const TRACKS: { key: TrajectoryTrack; label: string }[] = [
  { key: 'input', label: 'Input' },
  { key: 'model', label: 'Model' },
  { key: 'tools', label: 'Tools' },
];

type Props = {
  bars: TimelineBar[];
  onSelect: (key: string) => void;
};

export function TrajectoryTimeline({ bars, onSelect }: Props) {
  return (
    <div className="traj-overview">
      <div className="traj-ov-labels">
        {TRACKS.map((t) => (
          <span key={t.key}>{t.label}</span>
        ))}
      </div>
      <div className="traj-ov-tracks">
        {TRACKS.map((t) => (
          <div className="traj-track" key={t.key}>
            {bars
              .filter((b) => b.track === t.key)
              .map((b) => (
                <button
                  type="button"
                  key={b.key}
                  className={`traj-bar traj-bar-${t.key}`}
                  style={{ left: `${b.left}%`, width: `${b.width}%` }}
                  title={b.title}
                  onClick={() => onSelect(b.key)}
                  aria-label={b.title}
                />
              ))}
          </div>
        ))}
      </div>
    </div>
  );
}
