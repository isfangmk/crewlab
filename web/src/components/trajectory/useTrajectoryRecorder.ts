/**
 * 运行轨迹记录器：把 send 回调 / onLive 总线 / 权威快照三路输入归一进一份账本。
 *
 * 单一收口：所有事件都经 trajectoryIngest 的纯 reducer 写入，三路输入不再各写
 * 一份 record* 逻辑（那是「实时帧 + 历史 seed 硬拼」导致重复轮次/残留进行中的根因）。
 * 去重真相源 knownKeys 也在 reducer 里，实时与 seed 共用同一份。
 */
import { useCallback, useState } from 'react';
import type { ChatMessage } from '@/api/chat';
import type { ChatTurnAction } from '@/api/chat';
import {
  emptyLedger, ingestLedger, rebuildLedger,
  type LedgerState,
} from './trajectoryIngest';

export function useTrajectoryRecorder() {
  const [ledger, setLedger] = useState<LedgerState>(emptyLedger);

  const apply = useCallback((action: ChatTurnAction) => {
    setLedger((prev) => ingestLedger(prev, action));
  }, []);

  const reset = useCallback(() => setLedger(emptyLedger()), []);

  /** 权威快照一次性重建：done 帧 / getMessages wire 同款输入。 */
  const rebuild = useCallback((messages: ChatMessage[]) => {
    setLedger(rebuildLedger(messages));
  }, []);

  return {
    events: ledger.events,
    reset,
    ingest: apply,
    rebuild,
  };
}
