// 输入区上方的两枚胶囊：任务列表与多智能体协作。
// 状态来自 plan_updated / collaboration_updated 帧，重开页面由 GET 权威接口回填。
// 视觉克制：只用主题语义 token，单一强调色，不用彩色药丸堆砌。
import { useEffect, useState, type ReactNode } from 'react';
import type { CollaborationMember, PlanItem } from '@/api/chat';
import { Bot, ListChecks, Square, Users } from 'lucide-react';
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from '@/components/ui/Popover';
import { cn } from '@/lib/cn';

const PLAN_LABEL: Record<PlanItem['status'], string> = {
  todo: '未开始',
  running: '进行中',
  done: '已完成',
  failed: '失败',
};

const MEMBER_LABEL: Record<CollaborationMember['status'], string> = {
  running: '运行中',
  done: '已完成',
  failed: '失败',
  stopped: '已停止',
  superseded: '已替换',
};

// 状态只用小圆点 + 文字：进行中强调色脉冲，完成中性，失败警示色。
// 不给整行上色，避免多个彩色药丸并排造成的杂乱。
function Status({
  status,
  tr,
}: {
  status: PlanItem['status'] | CollaborationMember['status'];
  tr: (zh: string, en: string) => string;
}) {
  const tone =
    status === 'running'
      ? 'bg-accent animate-pulse-dot'
      : status === 'failed'
        ? 'bg-danger'
        : status === 'done'
          ? 'bg-ok'
          : status === 'stopped'
            ? 'bg-warn'
            : 'bg-text-faint';
  const label = PLAN_LABEL[status as PlanItem['status']] ?? MEMBER_LABEL[status as CollaborationMember['status']];
  return (
    <span className="inline-flex shrink-0 items-center gap-1 text-[11px] text-text-muted">
      <span className={cn('h-1.5 w-1.5 rounded-full', tone)} aria-hidden />
      {label}
    </span>
  );
}

// 运行中的成员每秒重算耗时；终态成员用落库的 created_at/updated_at 差值。
function useElapsed(member: CollaborationMember, now: number): string {
  const start = member.created_at ? Date.parse(member.created_at) : NaN;
  const end = member.status === 'running' || Number.isNaN(start)
    ? now
    : member.updated_at
      ? Date.parse(member.updated_at)
      : now;
  if (Number.isNaN(start) || Number.isNaN(end) || end < start) return '—';
  const sec = Math.max(0, Math.floor((end - start) / 1000));
  if (sec < 60) return `${sec}s`;
  return `${Math.floor(sec / 60)}m ${String(sec % 60).padStart(2, '0')}s`;
}

type Props = {
  plan: PlanItem[];
  members: CollaborationMember[];
  onOpenMember: (member: CollaborationMember) => void;
  onStopMember?: (member: CollaborationMember) => void;
  tr: (zh: string, en: string) => string;
};

// 胶囊触发器：图标 + 文案 + 计数，跟随主题的细边框卡片。
function Pill({
  icon,
  label,
  value,
}: {
  icon: ReactNode;
  label: string;
  value: string;
}) {
  return (
    <PopoverTrigger className="inline-flex h-7 items-center gap-1.5 rounded-full border border-border bg-card px-2.5 text-[11px] text-text-muted shadow-sm transition-colors hover:text-text">
      <span className="text-accent">{icon}</span>
      <span>{label}</span>
      <span className="font-semibold tabular-nums text-text">{value}</span>
    </PopoverTrigger>
  );
}

function MemberRow({
  member,
  now,
  onOpen,
  onStop,
  tr,
}: {
  member: CollaborationMember;
  now: number;
  onOpen: () => void;
  onStop: () => void;
  tr: (zh: string, en: string) => string;
}) {
  const elapsed = useElapsed(member, now);
  return (
    <div className="flex items-center gap-1 rounded-lg pr-1.5 transition-colors hover:bg-zinc-500/5">
      <button
        type="button"
        onClick={onOpen}
        className="flex min-w-0 flex-1 items-center gap-2 rounded-lg px-2 py-1.5 text-left"
      >
        <span className="grid h-6 w-6 shrink-0 place-items-center rounded-md bg-zinc-500/10 text-text-muted">
          <Bot size={13} aria-hidden />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[12px] font-medium text-text">{member.role}</span>
          <span className="block truncate text-[11px] text-text-faint" title={member.task}>
            {member.task}
          </span>
        </span>
        <span className="shrink-0 tabular-nums text-[11px] text-text-faint" title={tr('耗时', 'Elapsed')}>
          {elapsed}
        </span>
        <Status status={member.status} tr={tr} />
      </button>
      {member.status === 'running' && member.session_id && member.session_id !== 'pending' && (
        <button
          type="button"
          onClick={onStop}
          className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-text-faint transition-colors hover:bg-danger/10 hover:text-danger"
          title={tr('停止该子代理', 'Stop this sub-agent')}
          aria-label={tr('停止该子代理', 'Stop this sub-agent')}
        >
          <Square size={11} aria-hidden />
        </button>
      )}
    </div>
  );
}

export function TaskCollaborationPills({ plan, members, onOpenMember, onStopMember, tr }: Props) {
  const hasRunning = members.some((m) => m.status === 'running');
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!hasRunning) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [hasRunning]);

  if (plan.length === 0 && members.length === 0) return null;
  const doneCount = plan.filter((item) => item.status === 'done' || item.status === 'failed').length;
  // 与任务列表同口径：已完成/失败算已终结，停止与替换不算完成。
  const memberDoneCount = members.filter(
    (member) => member.status === 'done' || member.status === 'failed',
  ).length;

  return (
    <div className="flex flex-wrap items-center justify-center gap-2">
      {plan.length > 0 && (
        <Popover>
          <Pill
            icon={<ListChecks size={13} aria-hidden />}
            label={tr('任务', 'Plan')}
            value={`${doneCount}/${plan.length}`}
          />
          <PopoverContent align="center" side="top" className="w-80">
            <div className="mb-1.5 px-0.5 text-[11px] font-medium text-text-muted">
              {tr('任务列表', 'Task list')} · {doneCount}/{plan.length}
            </div>
            <ul className="flex flex-col gap-0.5">
              {plan.map((item) => (
                <li
                  key={item.key}
                  className="flex items-center gap-2 rounded-lg px-2 py-1.5 transition-colors hover:bg-zinc-500/5"
                >
                  <span
                    className={cn(
                      'min-w-0 flex-1 truncate text-[12px]',
                      item.status === 'done' ? 'text-text-faint line-through' : 'text-text',
                    )}
                    title={item.title}
                  >
                    {item.title}
                  </span>
                  {item.executor && (
                    <span className="shrink-0 text-[10px] text-text-faint">{item.executor}</span>
                  )}
                  <Status status={item.status} tr={tr} />
                </li>
              ))}
            </ul>
          </PopoverContent>
        </Popover>
      )}

      {members.length > 0 && (
        <Popover>
          <Pill
            icon={<Users size={13} aria-hidden />}
            label={tr('子代理', 'Agents')}
            value={`${memberDoneCount}/${members.length}`}
          />
          <PopoverContent align="center" side="top" className="w-96">
            <div className="mb-1.5 px-0.5 text-[11px] font-medium text-text-muted">
              {tr('子代理', 'Sub-agents')} · {memberDoneCount}/{members.length}
            </div>
            <div className="flex flex-col gap-0.5">
              {members.map((member) => (
                <MemberRow
                  key={`${member.role}-${member.session_id}`}
                  member={member}
                  now={now}
                  onOpen={() => onOpenMember(member)}
                  onStop={() => onStopMember?.(member)}
                  tr={tr}
                />
              ))}
            </div>
          </PopoverContent>
        </Popover>
      )}
    </div>
  );
}
