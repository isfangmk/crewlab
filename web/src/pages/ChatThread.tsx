import { useAssistantPage } from '@/lib/assistantPage';
import { toolResultHasArtifacts } from '@/lib/artifactResult';

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { errorText } from '@/lib/errors';
import { cn } from '@/lib/cn';

import { clearAllPending, clearPendingExcept } from '@/lib/messagePending';

import { useLocation, useNavigate, useParams } from 'react-router-dom';

import { ChatInput, type ModelSelection, type SubmitPayload } from '@/components/ChatInput';
import { MessageQueue } from '@/components/MessageQueue';
import { CHAT_QUEUE_CHANGED_EVENT } from '@/lib/useNotifications';

import {

  MessageBubble,

  askDisplayFromArgs,

  type ConfigDraftResult,

} from '@/components/MessageBubble';

import { AgentBadge } from '@/components/AgentBadge';
import { ArtifactsPanel } from '@/components/ArtifactsPanel';
import { TaskGraphWorkbench, type TaskGraphLocateTarget } from '@/components/taskgraph/TaskGraphWorkbench';

import { Download, GitBranch, PanelRight, Share2 } from 'lucide-react';

import {
  ErrorBanner, PageHeader, RowAction, Tabs, TabsList, TabsTrigger, flash
} from '@/components/ui';

import { TrajectoryView, useTrajectoryRecorder } from '@/components/trajectory';
import { ShareSessionDialog } from '@/components/ShareSessionDialog';

import {

  getMessages,

  listModels,

  stopSession,

  streamMessage,

  streamEditResend,

  forkSession,

  exportSession,

  updateSessionModel,

  updateSessionPrefs,

  getSession,

  updateSessionAgent,

  uploadChatAttachment,

  addQueueItem,

  getQueue,

  deleteQueueItem,

  updateQueueItem,

  interjectQueueItem,

  type ChatMessage,

  type ChatSession,

  type LLMProvider,

  type Mention,

  type ImageAttachment,

  type MessageStats,

  type PostMessageResponse,

  type QueueItem,

  type StreamCallbacks,

  type ArtifactInlineStreamEvent,
} from '@/api/chat';

import type { InterpreterArtifact } from '@/components/InterpreterArtifacts';

import { listAgents, type AgentSummary } from '@/api/agents';

import { listApprovals, type Approval } from '@/api/approvals';
import { CHAT_LIVE_EVENT, emitChatLive, type ChatLiveDetail } from '@/lib/chatLiveBus';

import { ApiError } from '@/api/client';

import { invalidateChatSessions } from '@/store/chatSessions';

import { useModelSelection } from '@/store/modelSelection';

import { usePermissions } from '@/store/me';

import { useI18n } from '@/i18n/locale';

import { buildConfigDraftConfirmMessage, configDraftApplyTool } from '@/lib/configDraftConfirmation';
import {
  COLLAPSE_THRESHOLD,
  collapsedMessageCount,
} from '@/lib/historyCollapse';

import {

  getChatTurnController,

  subscribeChatTurns,

  registerChatTurnController,

  unregisterChatTurnController,

} from '@/lib/chatTurnRegistry';

import { attachActiveTurn } from '@/lib/chatTurnAttach';



type LocationState = {
  initialPrompt?: string;
  initialAttachments?: File[];
  thinkingEnabled?: boolean;
  webSearchEnabled?: boolean;
  /** 消息检索跳转：加载后滚动定位并高亮该消息 */
  focusMessageId?: string;
} | null;



/** done 帧 → 回答统计；只收已知键，缺失不补 0（禁止假 0）。 */
function statsFromDone(reply: PostMessageResponse | undefined): MessageStats | null {

  if (!reply) return null;

  const stats: MessageStats = {};

  if (typeof reply.duration_ms === 'number') stats.duration_ms = reply.duration_ms;

  const usage = reply.usage;

  if (usage && typeof usage.prompt_tokens === 'number') stats.prompt_tokens = usage.prompt_tokens;

  if (usage && typeof usage.completion_tokens === 'number') stats.completion_tokens = usage.completion_tokens;

  if (usage && typeof usage.total_tokens === 'number') stats.total_tokens = usage.total_tokens;

  return Object.keys(stats).length > 0 ? stats : null;

}



export default function ChatThreadPage() {

  const { tr, locale } = useI18n();

  const { isViewer } = usePermissions();

  const { sessionId = '' } = useParams<{ sessionId: string }>();

  const location = useLocation();

  const navigate = useNavigate();

  const initialPrompt = (location.state as LocationState)?.initialPrompt;

  const initialAttachments = (location.state as LocationState)?.initialAttachments;

  const focusMessageId = (location.state as LocationState)?.focusMessageId;

  const [highlightedId, setHighlightedId] = useState<string | null>(null);



  const [sessionMeta, setSessionMeta] = useState<ChatSession | null>(null);

  const sessionTitle = sessionMeta?.title;

  const sessionAgentID = sessionMeta?.agent_id;



  const [messages, setMessages] = useState<ChatMessage[]>([]);

  // 页级视图：对话 / 运行轨迹。轨迹是事件流的只读投影，与消息流并存互不影响。
  type ThreadView = 'chat' | 'trajectory';
  const [view, setView] = useState<ThreadView>('chat');
  const traj = useTrajectoryRecorder();

  // 思考耗时唯一真相源：轨迹 recorder 的 durationMs（后端 monotonic，与账本同源）。
  // 对话页思考面板按 messageId 注入，刷新后由 seed 从落库 stats 恢复，不再各存一份。
  const thinkingDurationByMessage = useMemo(() => {
    const map = new Map<string, number>();
    for (const e of traj.events) {
      if (e.type === 'thinking' && e.messageId && e.durationMs != null) {
        map.set(e.messageId, e.durationMs);
      }
    }
    return map;
  }, [traj.events]);

  // 是否展开被折叠的较早历史。纯展示状态，切换会话时在下面的 effect 里重置。
  const [showAllHistory, setShowAllHistory] = useState(false);

  // Artifacts 侧栏：开关 + 刷新信号（代码解释器 tool_end 后递增触发重新拉取）
  const [showArtifacts, setShowArtifacts] = useState(false);
  const [artifactTick, setArtifactTick] = useState(0);

  // 正文内联图表：后端在正文锚点命中时发 artifact_inline，按 message_id + anchor 缓存，
  // 让 AssistantBubble 在正文流式写到锚点时就地渲染，不等回答结束。
  const [inlineArtifacts, setInlineArtifacts] = useState<Record<string, Record<string, InterpreterArtifact>>>({});
  const addInlineArtifact = (e: ArtifactInlineStreamEvent) => {
    setInlineArtifacts((prev) => {
      const byAnchor = prev[e.message_id] ?? {};
      if (byAnchor[e.anchor] !== undefined) return prev;
      return { ...prev, [e.message_id]: { ...byAnchor, [e.anchor]: { ...e.artifact } } };
    });
  };

  // 任务图工作台侧栏：开关 + 定位请求（引用角标/任务图卡跳转，seq 变化触发滚动）
  const [showGraphWorkbench, setShowGraphWorkbench] = useState(false);
  const [graphLocate, setGraphLocate] = useState<(TaskGraphLocateTarget & { seq: number }) | null>(null);

  // 引用角标/任务图卡 → 右栏工作台定位
  const locateInGraphWorkbench = (target: TaskGraphLocateTarget) => {
    setShowGraphWorkbench(true);
    setGraphLocate({ ...target, seq: Date.now() });
  };

  // 会话内任务图发现总数：汇总正文的 [n] 引用角标按它渲染（工具卡是独立消息，取全局）
  const findingCount = useMemo(() => {
    let total = 0;
    for (const m of messages) {
      const calls = [...(m.tool_calls ?? []), ...(m.tool_call ? [m.tool_call] : [])];
      for (const tc of calls) {
        if (tc.name !== 'submit_task_graph' && tc.name !== 'get_task_graph') continue;
        const nodes = (tc.result as { nodes?: { findings?: unknown[] }[] } | undefined)?.nodes ?? [];
        for (const node of nodes) total += node.findings?.length ?? 0;
      }
    }
    return total;
  }, [messages]);

  const [submitting, setSubmitting] = useState(false);

  // 对话帧流断线重连次数：>0 时思考指示器改显"连接中断，正在恢复…"，
  // done/error 收口归零。仅 UI 提示，不参与回合状态。
  const [reconnectAttempt, setReconnectAttempt] = useState(0);

  // 执行态（计划/排查）独立于聊天回合：带外启动，单独锁输入框直到收口
  const [execBusy, setExecBusy] = useState(false);

  // 当前会话的排队消息（回答中入队、回合结束后由后端依次消费）。
  const [queueItems, setQueueItems] = useState<QueueItem[]>([]);
  const [removingQueueId, setRemovingQueueId] = useState<string | null>(null);

  // 拉队列：本标签入队/删除后主动刷新，也供全局 queue_changed 通知触发。
  const refreshQueue = useCallback(() => {
    if (!sessionId) { setQueueItems([]); return; }
    void getQueue(sessionId)
      .then((r) => setQueueItems(r.items ?? []))
      .catch(() => {});
  }, [sessionId]);

  const [error, setError] = useState<string | null>(null);

  // 输入框草稿提升为受控：建议问题点击后借此把文本填进输入框
  const [draft, setDraft] = useState('');

  const [loading, setLoading] = useState(true);

  const [shareOpen, setShareOpen] = useState(false);

  // 本次会话内已被用户决定的审批 id：卡片在 tool_end 之前仍带 pending_approval 快照，
  // 用它避免底栏继续显示「等待你确认」。
  const [decidedApprovals, setDecidedApprovals] = useState<Set<string>>(new Set());

  const scrollerRef = useRef<HTMLDivElement | null>(null);

  const sentInitialRef = useRef(false);

  // abortRef holds the in-flight turn's AbortController so Esc can cancel the

  // stream client-side (instant UI) alongside the server-side stop call.

  const abortRef = useRef<AbortController | null>(null);

  const localStreams = useRef(new WeakSet<AbortController>());

  // React Router reuses this page between /chat/:sessionId routes. Keep the

  // visible session explicit so callbacks from an older stream cannot mutate it.

  const activeSessionRef = useRef(sessionId);

  // stickToBottomRef tracks whether new messages should auto-scroll the

  // viewport down. Default true (fresh thread starts at bottom); flips

  // to false when the user manually scrolls up to read older context,

  // back to true when they scroll back to within 120px of the bottom.

  //

  // Why a ref instead of computing distance inside the auto-scroll

  // effect: when a new message lands, React appends it to the DOM

  // BEFORE the effect runs, so el.scrollHeight has already grown. The

  // post-update distance always reads as large for any reasonably

  // tall new bubble (assistant content, RCA table, etc.) → the

  // distance ≤ 80 guard incorrectly concludes "user scrolled up" and

  // bails. The ref captures the user's intent at scroll time, not at

  // measurement time.

  const stickToBottomRef = useRef(true);



  // Per-session model selection + provider catalog. The catalog is

  // fetched once on mount; the selection persists in component state

  // for the lifetime of the open chat thread (the SPA spec calls this

  // "session-level state"). Empty providers → ChatInput hides the

  // selector entirely.

  const [providers, setProviders] = useState<LLMProvider[]>([]);

  // 会话已绑定模型则用之；未绑定则用模型目录默认值。

  const [catalogDefault, setCatalogDefault] = useState<ModelSelection | null>(null);

  // 用 useMemo 固定引用：下面的「模型已同步」副作用按对象引用比较，

  // 每次渲染新建字面量会让副作用白跑一遍。

  const persistedSessionModel = useMemo<ModelSelection | null>(() => {

    const provider = sessionMeta?.provider ?? '';

    const model = sessionMeta?.model ?? '';

    // 空串 = 会话未绑定模型，交给 catalogDefault 兜底。

    if (provider === '' || model === '') return null;

    return { provider, model };

  }, [sessionMeta?.provider, sessionMeta?.model]);

  const [pendingSessionModel, setPendingSessionModel] = useState<ModelSelection | null>(null);

  const selectedModel = pendingSessionModel ?? persistedSessionModel ?? catalogDefault;

  // Web-search toggle is per-thread (not per-message): once a user

  // enables it for a topic, every follow-up turn until they disable it

  // also exposes the skill. Defaults ON because SearXNG (default provider)

  // is zero-key zero-quota inside our compose stack — no cost to expose.

  // 开关随会话持久化（每个会话各自记住）：数据源是会话行，切换写穿 PATCH，
  // 会话数据刷新时回灌，换页面 / 跨标签页打开即同步。

  const [thinkingEnabled, setThinkingEnabled] = useState(false);

  const [webSearchEnabled, setWebSearchEnabled] = useState(false);

  const thinkingEnabledRef = useRef(thinkingEnabled);

  const webSearchEnabledRef = useRef(webSearchEnabled);

  // 最近一次本地切换时间；早于它的数据回包视为过期，不回灌

  const prefsToggledAtRef = useRef(0);

  // 开关写回在途：回灌跳过，避免旧值冲掉刚切的开关

  const prefsPatchInFlightRef = useRef(false);

  useEffect(() => { thinkingEnabledRef.current = thinkingEnabled; }, [thinkingEnabled]);

  useEffect(() => { webSearchEnabledRef.current = webSearchEnabled; }, [webSearchEnabled]);

  // 会话数据 → 本地开关回灌；startedAt 早于最近一次本地切换时丢弃

  const applySessionPrefs = useCallback(

    (p: { thinking_enabled?: boolean; web_search_enabled?: boolean }, startedAt: number) => {

      if (startedAt < prefsToggledAtRef.current || prefsPatchInFlightRef.current) return;

      if (typeof p.thinking_enabled === 'boolean') {

        setThinkingEnabled(p.thinking_enabled);

        thinkingEnabledRef.current = p.thinking_enabled;

      }

      if (typeof p.web_search_enabled === 'boolean') {

        setWebSearchEnabled(p.web_search_enabled);

        webSearchEnabledRef.current = p.web_search_enabled;

      }

    },

    [],

  );

  // 切换开关：本地即时生效 + 写穿会话数据；失败回滚并提示

  const handleThinkingToggle = useCallback(

    (next: boolean) => {

      const prev = thinkingEnabledRef.current;

      setThinkingEnabled(next);

      thinkingEnabledRef.current = next;

      prefsToggledAtRef.current = Date.now();

      prefsPatchInFlightRef.current = true;

      updateSessionPrefs(sessionId, { thinkingEnabled: next })

        .catch(() => {

          setThinkingEnabled(prev);

          thinkingEnabledRef.current = prev;

          setError(tr('思考开关保存失败', 'Failed to save thinking toggle'));

        })

        .finally(() => {

          prefsPatchInFlightRef.current = false;

        });

    },

    [sessionId, tr],

  );

  const handleWebSearchToggle = useCallback(

    (next: boolean) => {

      const prev = webSearchEnabledRef.current;

      setWebSearchEnabled(next);

      webSearchEnabledRef.current = next;

      prefsToggledAtRef.current = Date.now();

      prefsPatchInFlightRef.current = true;

      updateSessionPrefs(sessionId, { webSearchEnabled: next })

        .catch(() => {

          setWebSearchEnabled(prev);

          webSearchEnabledRef.current = prev;

          setError(tr('联网搜索开关保存失败', 'Failed to save web-search toggle'));

        })

        .finally(() => {

          prefsPatchInFlightRef.current = false;

        });

    },

    [sessionId, tr],

  );

  const [agents, setAgents] = useState<AgentSummary[]>([]);

  useEffect(() => {
    const st = location.state as LocationState;
    if (typeof st?.thinkingEnabled === 'boolean') {
      setThinkingEnabled(st.thinkingEnabled);
      thinkingEnabledRef.current = st.thinkingEnabled;
    }
    if (typeof st?.webSearchEnabled === 'boolean') {
      setWebSearchEnabled(st.webSearchEnabled);
      webSearchEnabledRef.current = st.webSearchEnabled;
    }
    // 只在进入会话时吃一次 location.state
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId]);



  useEffect(() => {

    let cancelled = false;

    listModels()

      .then((cat) => {

        if (cancelled) return;

        setProviders(cat.providers ?? []);

        if (cat.default && cat.default.provider) {

          setCatalogDefault({ provider: cat.default.provider, model: cat.default.model || '' });

        }

      })

      .catch(() => {

        if (!cancelled) setProviders([]);

      });

    return () => {

      cancelled = true;

    };

  }, []);



  useEffect(() => {

    setPendingSessionModel(null);

    setDecidedApprovals(new Set());

  }, [sessionId]);

  // 分页后不能靠全量列表找元数据，按 id 拉取当前会话。
  useEffect(() => {
    if (sessionId === '') {
      setSessionMeta(null);
      return;
    }
    let cancelled = false;
    const prefsRequestedAt = Date.now();
    void getSession(sessionId)
      .then((session) => {
        if (!cancelled) {
          setSessionMeta(session);
          applySessionPrefs(session, prefsRequestedAt);
        }
      })
      .catch((e: Error) => {
        if (!cancelled) {
          setSessionMeta(null);
          setError(e instanceof ApiError ? e.message : e.message);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [sessionId, applySessionPrefs]);

  useEffect(() => {

    if (!pendingSessionModel || !persistedSessionModel) return;

    if (pendingSessionModel.provider === persistedSessionModel.provider && pendingSessionModel.model === persistedSessionModel.model) {

      setPendingSessionModel(null);

    }

  }, [pendingSessionModel, persistedSessionModel]);



  
  useEffect(() => {
    let cancelled = false;
    listAgents()
      .then((r) => {
        if (cancelled) return;
        if (!Array.isArray(r.items)) {
          throw new Error('助理列表缺少 items');
        }
        setAgents(r.items);
      })
      .catch((e: Error) => {
        if (!cancelled) setError(e.message);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  async function handleSessionAgentChange(agentId: string) {
    if (submitting) {
      throw new Error('回合进行中不可切换助理');
    }
    if (agentId === '') {
      throw new Error('agent_id 不能为空');
    }
    setError(null);
    try {
      await updateSessionAgent(sessionId, agentId);
      invalidateChatSessions();
      setSessionMeta(await getSession(sessionId));
    } catch (e) {
      setError(errorText(e));
      throw e;
    }
  }

  async function handleSessionModelChange(selection: ModelSelection) {

    setPendingSessionModel(selection);

    try {

      await updateSessionModel(sessionId, selection.provider, selection.model);

      // 同步全局偏好，下次新建会话沿用本次选择

      useModelSelection.getState().setSelected(selection);

      invalidateChatSessions();

      setSessionMeta(await getSession(sessionId));

    } catch (err) {

      setPendingSessionModel(null);

      setError((err as Error).message || tr('保存会话模型失败', 'Failed to save session model'));

    }

  }



  // Initial load + idle refresh.

  // The session is shared with the IM bridge (Feishu / DingTalk), so

  // turns can arrive from a separate user agent while the web page is

  // open. We re-fetch every 5s — but only when the tab is visible and

  // no local SSE stream is in flight, so the poll never clobbers an

  // in-progress reply being streamed into `messages` from `send()`.

  const submittingRef = useRef(false);

  useEffect(() => { submittingRef.current = submitting; }, [submitting]);



  useEffect(() => {

    activeSessionRef.current = sessionId;

    const controller = getChatTurnController(sessionId);

    abortRef.current = controller;

    const sessionSubmitting = controller !== null;

    submittingRef.current = sessionSubmitting;

    setSubmitting(sessionSubmitting);

    // 执行锁不跨会话继承：上一会话的执行卡卸载不会再发终态事件
    setExecBusy(false);

    setError(null);

    setMessages([]);

    traj.reset();

    setShowAllHistory(false);

    setLoading(true);

    sentInitialRef.current = false;

    stickToBottomRef.current = true;

  }, [sessionId]);



  useEffect(() => {

    if (!sessionId) return;

    let cancelled = false;



    // The poll always replaces the message list wholesale, which means

    // every 5s React sees a brand-new array reference even when the

    // content hasn't changed. That re-triggers the auto-scroll effect

    // below (which yanked users back to the bottom while they were

    // reading — perceived as "scrolling makes content jump / duplicate").

    // Fingerprint the response and skip setMessages when nothing

    // actually changed.

    const fingerprintRef = { current: '' };

    // Other views own their SSE callbacks. Keep polling their messages and pending approvals.

    const ownsStream = () => {

      const controller = getChatTurnController(sessionId);

      return controller !== null && localStreams.current.has(controller);

    };

    let nextRequest = 0;

    let lastApplied = 0;

    const refetch = (initial: boolean) => {

      const request = ++nextRequest;

      if (initial) setLoading(true);

      Promise.all([

        getMessages(sessionId),

        // 刷新后 SSE 帧已丢：从本会话仍 pending 的审批重建行内确认卡；非管理员 403 → []。

        // (the inbox is admin-gated; the card just won't reappear for them).

        // Non-admins 403 here → 空列表（收件箱是管理员专属，卡片只是不再出现）。
        // 其他错误（500 / 网络故障）必须显式冒泡，不能伪装成「没有待审批」。
        listApprovals({ status: 'pending' }).catch((err: unknown) => {
          if (err instanceof ApiError && err.status === 403) return { items: [] as Approval[] };
          throw err;
        }),

      ])

        .then(([r, ap]) => {

          if (cancelled || request < lastApplied || ownsStream()) return;

          lastApplied = request;

          const items = (r.items ?? []).map((m) => {

            if (m.kind === 'tool_card' || m.role === 'tool') {

              if (!m.tool_call) {

                throw new Error(`历史工具卡缺少 tool_call: ${m.id}`);

              }

              return { ...m, kind: 'tool_card' as const, role: 'tool' as const, tool_call: m.tool_call };

            }

            if (m.kind === 'tool_intent') {

              return { ...m, role: 'assistant' as const, kind: 'tool_intent' as const };

            }

            return m;

          });

          const pending = (ap.items ?? []).filter((a) => a.session_id === sessionId);

          // 工具卡已带 pending_approval 时不再追加 inbox 卡，避免重复
          const seenApprovalIds = new Set(
            items
              .map((m) => {
                const result = m.tool_call?.result;
                if (!result || typeof result !== 'object') return '';
                const id = (result as { approval_id?: unknown }).approval_id;
                return typeof id === 'string' ? id : '';
              })
              .filter((id) => id !== ''),
          );
          const orphanApprovals = pending.filter((a) => !seenApprovalIds.has(a.id));
          const merged = orphanApprovals.length
            ? [...items, ...orphanApprovals.map(approvalCardMessage)]
            : items;

          // 指纹含工具卡 status / result.status，避免只更新中间工具卡时漏刷

          const last = items[items.length - 1];

          const toolFp = items

            .filter((m) => m.kind === 'tool_card' || m.role === 'tool')

            .map((m) => {

              const tc = m.tool_call;

              const resultStatus =

                tc?.result && typeof tc.result === 'object'

                  ? String((tc.result as { status?: unknown }).status ?? '')

                  : '';

              return `${m.id}:${tc?.status ?? ''}:${resultStatus}`;

            })

            .join(',');

          const fp = `${items.length}|${last?.id ?? ''}|${last?.content?.length ?? 0}|${pending

            .map((a) => a.id)

            .join(',')}|${toolFp}`;

          if (!initial && fp === fingerprintRef.current) return;

          fingerprintRef.current = fp;

          setMessages(merged);

          // 历史消息补进轨迹账本（只补未 seed 过的 key，不覆盖实时已合并内容）。
          traj.seedFromMessages(merged);

        })

        .catch((err: unknown) => {

          if (cancelled || request < lastApplied || !initial || ownsStream()) return;

          // 历史消息读取失败必须显式暴露，不能把会话显示成「空」。

          setMessages([]);

          setError(err instanceof Error ? err.message : '消息读取失败');

        })

        .finally(() => {

          if (!cancelled && initial) setLoading(false);

        });

    };



    refetch(true);

    const tick = () => {

      if (cancelled) return;

      if (document.visibilityState !== 'visible') return;

      if (ownsStream()) return;

      refetch(false);

    };

    const unsubscribe = subscribeChatTurns(id => {

      if (id !== sessionId) return;

      const controller = getChatTurnController(id);

      abortRef.current = controller;

      submittingRef.current = controller !== null;

      setSubmitting(controller !== null);

      if (!controller) refetch(false);

    });

    // 轮询降级为兜底：正常由全局通知（chat_refetch/graph_finished）经 onChatRefetch
    // 即时拉齐；这里仅 30s 兜底一次，防止偶发通知丢失导致画面长期不刷新。
    const intervalID = window.setInterval(tick, 30_000);

    // 审批卡本地/跨页决策后立刻拉齐续跑消息

    const onChatRefetch = () => {

      if (cancelled) return;

      refetch(false);

    };

    window.addEventListener('ongrid:chat-refetch', onChatRefetch);

    // 切回本标签立即拉齐（含开关 prefs）：tick 的可见性门会跳过后台标签，
    // 开关同步按「切到/打开该页面即同步」的语义在这里做，后台不空转请求。
    const onVisible = () => {

      if (cancelled || document.visibilityState !== 'visible') return;

      refetch(false);

      const prefsRequestedAt = Date.now();

      void getSession(sessionId)

        .then((session) => applySessionPrefs(session, prefsRequestedAt))

        .catch(() => {});

    };

    document.addEventListener('visibilitychange', onVisible);

    return () => {

      cancelled = true;

      unsubscribe();

      window.clearInterval(intervalID);

      window.removeEventListener('ongrid:chat-refetch', onChatRefetch);

      document.removeEventListener('visibilitychange', onVisible);

    };

  }, [sessionId, applySessionPrefs]);

  // 队列刷新：切到本会话时拉取一次；全局 queue_changed 通知（经 useNotifications
  // 翻译成 window 事件）只刷新当前会话，避免被别的会话变更误导。
  useEffect(() => {
    refreshQueue();
    const onQueueChanged = (ev: Event) => {
      const detail = (ev as CustomEvent<{ session_id?: string }>).detail;
      if (detail && detail.session_id && detail.session_id !== sessionId) return;
      refreshQueue();
    };
    window.addEventListener(CHAT_QUEUE_CHANGED_EVENT, onQueueChanged);
    return () => window.removeEventListener(CHAT_QUEUE_CHANGED_EVENT, onQueueChanged);
  }, [refreshQueue, sessionId]);

  // 多标签页续流：打开/切到本会话时，若 Redis 登记有进行中回合且不是本标签发起的，
  // attach 该回合事件流，补发已产出帧并续推后续帧（走 onLive 复用同一套渲染）。
  useEffect(() => {
    if (!sessionId) return;
    // 本标签正在发（自己持有 controller）时由自己的 SSE 路径消费，不重复 attach
    if (getChatTurnController(sessionId) !== null) return;
    const ctrl = new AbortController();
    void attachActiveTurn(sessionId, ctrl.signal).catch(() => {});
    return () => ctrl.abort();
  }, [sessionId]);

  // 审批 SSE 续跑：把增量帧接到当前会话消息列表，恢复打字机
  useEffect(() => {
    const onLive = (ev: Event) => {
      const detail = (ev as CustomEvent<ChatLiveDetail>).detail;
      if (!detail) return;
      if (detail.type === 'busy') {
        submittingRef.current = detail.busy;
        setSubmitting(detail.busy);
        return;
      }
      if (detail.type === 'exec') {
        setExecBusy(detail.busy);
        return;
      }
      if (detail.type === 'approval_decided') {
        setDecidedApprovals((prev) => {
          if (prev.has(detail.approvalId)) return prev;
          const next = new Set(prev);
          next.add(detail.approvalId);
          return next;
        });
        return;
      }
      if (detail.type === 'turn_done') {
        // 带外回合收口（审批续跑 / 跨标签 attach）：与 send() 的 onDone 对齐，
        // 清掉流式残留 pending，放开「猜你想问」等收口后才可点的入口。
        setMessages((prev) => clearAllPending(prev));
        traj.recordDone(undefined);
        return;
      }
      if (detail.type === 'thinking_delta') {
        if (!thinkingEnabledRef.current) return;
        const e = detail.event;
        if (!e.message_id || typeof e.delta !== 'string') return;
        traj.recordDelta(e, 'thinking');
        setMessages((prev) => {
          const idx = prev.findIndex((m) => m.id === e.message_id);
          if (idx >= 0) {
            const next = prev.slice();
            const cur = next[idx];
            next[idx] = {
              ...cur,
              content: `${cur.content ?? ''}${e.delta}`,
              pending: e.partial === true,
              kind: 'thinking',
            };
            return next;
          }
          return [
            ...prev,
            {
              id: e.message_id,
              role: 'assistant',
              content: e.delta,
              pending: e.partial === true,
              kind: 'thinking',
              // 流式合成卡先记本地首达时刻，refetch 后以服务端为准
              created_at: new Date().toISOString(),
            },
          ];
        });
        return;
      }
      if (detail.type === 'assistant_delta') {
        const e = detail.event;
        if (!e.message_id || typeof e.delta !== 'string') return;
        traj.recordDelta(e, 'assistant');
        setMessages((prev) => {
          const closed = prev.map((m) =>
            m.kind === 'thinking' && m.pending ? { ...m, pending: false } : m,
          );
          const idx = closed.findIndex((m) => m.id === e.message_id);
          if (idx >= 0) {
            const next = closed.slice();
            const cur = next[idx];
            next[idx] = {
              ...cur,
              content: `${cur.content ?? ''}${e.delta}`,
              pending: e.partial === true,
            };
            return next;
          }
          return [
            ...closed,
            {
              id: e.message_id,
              role: 'assistant',
              content: e.delta,
              pending: e.partial === true,
              // 流式合成卡先记本地首达时刻，refetch 后以服务端为准
              created_at: new Date().toISOString(),
            },
          ];
        });
        return;
      }
      if (detail.type === 'tool_start') {
        const t = detail.event;
        traj.recordToolStart(t);
        // 任务图提交：自动展开右栏看实时拓扑进度
        if (t.name === 'submit_task_graph') {
          setShowGraphWorkbench(true);
        }
        const card: ChatMessage = {
          id: `tool-card-${t.tool_call_id}`,
          role: 'tool',
          kind: 'tool_card',
          // 工具返回前回合未收口：禁点草稿卡的执行按钮；done 时统一清 pending
          pending: true,
          // 流式合成卡先记本地首达时刻，refetch 后以服务端为准
          created_at: new Date().toISOString(),
          tool_call: {
            id: t.tool_call_id,
            name: t.name,
            device_id: t.device_id,
            status: 'pending',
            arguments: t.arguments,
            arguments_raw: t.arguments_raw,
          },
        };
        setMessages((prev) => {
          if (prev.some((m) => m.id === card.id)) return prev;
          return [...prev, card];
        });
        return;
      }
      if (detail.type === 'tool_end') {
        const t = detail.event;
        traj.recordToolEnd(t);
        const targetId = `tool-card-${t.tool_call_id}`;
        setMessages((prev) =>
          prev.map((m) =>
            m.id === targetId
              ? {
                  ...m,
                  tool_call: {
                    id: t.tool_call_id,
                    name: t.name,
                    device_id: t.device_id,
                    status: t.status,
                    duration_ms: t.duration_ms,
                    error: t.error,
                    arguments: m.tool_call?.arguments ?? t.arguments,
                    arguments_raw: m.tool_call?.arguments_raw ?? t.arguments_raw,
                    result: t.result,
                    result_raw: t.result_raw,
                  },
                }
              : m,
          ),
        );
        // 代码解释器执行完成：刷新 Artifacts 侧栏；只有真产出物才自动展开
        if (t.name === 'run_python') {
          setArtifactTick((v) => v + 1);
          if (toolResultHasArtifacts(t.result)) setShowArtifacts(true);
        }
        // submit_task_graph 落库（后台回合路径）：通知右栏工作台切到新图
        if (t.name === 'submit_task_graph' && t.status === 'success') {
          const newUid = (t.result as { graph_uid?: string } | undefined)?.graph_uid;
          if (newUid) emitChatLive({ type: 'graph_created', graphUid: newUid });
        }
      }
      if (detail.type === 'artifact_inline') {
        traj.recordArtifact();
        addInlineArtifact(detail.event);
        return;
      }
    };
    window.addEventListener(CHAT_LIVE_EVENT, onLive);
    return () => window.removeEventListener(CHAT_LIVE_EVENT, onLive);
  }, []);

  // If we got here from Home with an initialPrompt and the session is

  // still empty (Home only creates the session — it doesn't post the

  // first message), drive the agent loop ourselves so the user sees

  // tool cards as they happen.

  useEffect(() => {

    if (loading) return;

    if ((!initialPrompt && !initialAttachments?.length) || !sessionId || sentInitialRef.current) return;

    if (messages.length > 0) {

      // Session already has messages (e.g. user navigated back); skip.

      sentInitialRef.current = true;

      return;

    }

    sentInitialRef.current = true;

    const st = location.state as LocationState;
    void send(initialPrompt ?? '', [], {
      attachments: initialAttachments,
      thinkingEnabled: typeof st?.thinkingEnabled === 'boolean' ? st.thinkingEnabled : thinkingEnabledRef.current,
      webSearchEnabled: typeof st?.webSearchEnabled === 'boolean' ? st.webSearchEnabled : webSearchEnabledRef.current,
    });

    // send 每次渲染都是新引用，放进依赖会导致 effect 反复触发；
    // sentInitialRef 已保证只发一次，因此这里只依赖触发源。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loading, initialPrompt, initialAttachments, sessionId, messages.length]);



  // Auto-scroll to bottom — but ONLY if the user hasn't scrolled up.

  // Driven by stickToBottomRef (see its definition above for why we

  // can't measure distance post-update). The onScroll listener wired

  // on the scroller flips the ref when the user takes manual control.

  useEffect(() => {

    const el = scrollerRef.current;

    if (!el) return;

    // 消息检索跳转：由 focus effect 定位，不让自动滚动抢到底部。
    if (focusMessageId && messages.some((m) => m.id === focusMessageId)) return;

    if (stickToBottomRef.current) {

      el.scrollTop = el.scrollHeight;

    }

  }, [messages, focusMessageId]);


  // 消息检索定位：目标消息加载后滚动居中并临时高亮，2.5s 后复位。
  // 先展开折叠历史，确保目标消息一定在 DOM 中；下一帧再 scrollIntoView。
  useEffect(() => {
    if (!focusMessageId) return;
    if (!messages.some((m) => m.id === focusMessageId)) return;
    setShowAllHistory(true);
    stickToBottomRef.current = false;
    let timer = 0;
    const raf = requestAnimationFrame(() => {
      const el = document.getElementById(`msg-${focusMessageId}`);
      if (!el) return;
      el.scrollIntoView({ behavior: 'smooth', block: 'center' });
      setHighlightedId(focusMessageId);
      timer = window.setTimeout(() => setHighlightedId(null), 2500);
    });
    return () => {
      cancelAnimationFrame(raf);
      if (timer) window.clearTimeout(timer);
    };
  }, [focusMessageId, messages]);



  // onScrollerScroll updates stickToBottomRef from the user's actual

  // position. 120px slack tolerates "almost at bottom" without losing

  // sticky mode (user clicking just above the latest message to copy

  // text, transient layout shifts as a tool card lands). useCallback

  // so React doesn't reattach the listener on every render.

  const onScrollerScroll = useCallback(() => {

    const el = scrollerRef.current;

    if (!el) return;

    const distance = el.scrollHeight - el.scrollTop - el.clientHeight;

    stickToBottomRef.current = distance <= 120;

  }, []);



  // 回答中排队：上传附件后调 queue API，不打断当前回合；入队后主动刷新并清草稿。
  async function enqueue(payload: SubmitPayload) {
    if (!sessionId) return;
    setError(null);
    let attachmentIds: string[] = [];
    try {
      attachmentIds = await Promise.all(
        (payload.attachments ?? []).map((file) => uploadChatAttachment(sessionId, file)),
      ).then((items) => items.map((item) => item.id));
      await addQueueItem(sessionId, {
        content: payload.text,
        provider: selectedModel?.provider,
        model: selectedModel?.model,
        thinking_enabled: thinkingEnabledRef.current,
        web_search_enabled: webSearchEnabledRef.current,
        attachment_ids: attachmentIds,
        mentions: payload.mentions,
      });
      refreshQueue();
      flash('ok', tr('已加入队列', 'Added to queue'));
    } catch (err) {
      setError((err as Error).message || tr('入队失败', 'Failed to queue message'));
      flash('err', tr('入队失败', 'Failed to queue message'));
    }
  }

  // 删除排队消息：调 DELETE API 后主动刷新（同时全局通知会让其他标签页同步）。
  async function removeQueueItem(itemId: string) {
    if (!sessionId) return;
    setRemovingQueueId(itemId);
    try {
      await deleteQueueItem(sessionId, itemId);
      refreshQueue();
    } catch (err) {
      flash('err', (err as Error).message || tr('删除排队消息失败', 'Failed to remove queued message'));
    } finally {
      setRemovingQueueId(null);
    }
  }

  // 插话：标记该条优先 + 打断当前回合并立即执行。busy 时才有意义。
  async function interjectItem(itemId: string) {
    if (!sessionId) return;
    setRemovingQueueId(itemId);
    try {
      await interjectQueueItem(sessionId, itemId);
      refreshQueue();
      flash('ok', tr('已插话，将优先回答', 'Interjected — will reply first'));
    } catch (err) {
      flash('err', (err as Error).message || tr('插话失败', 'Failed to interject'));
    } finally {
      setRemovingQueueId(null);
    }
  }

  // 原地修改排队项正文；位置不变，轮到它时按新正文执行。
  async function updateItem(itemId: string, content: string) {
    if (!sessionId) return;
    setRemovingQueueId(itemId);
    try {
      await updateQueueItem(sessionId, itemId, content);
      refreshQueue();
    } catch (err) {
      flash('err', (err as Error).message || tr('修改排队消息失败', 'Failed to update queued message'));
    } finally {
      setRemovingQueueId(null);
    }
  }

  async function send(

    content: string,

    mentions: Mention[],

    opts: {
      expectedTool?: string;
      displayContent?: string;
      attachments?: File[];
      thinkingEnabled?: boolean;
      webSearchEnabled?: boolean;
      /** 编辑重发：目标用户消息 id；传了就截断其后投影再重发。 */
      editMessageId?: string;
      /** 编辑重发时沿用原消息的图片附件。 */
      editAttachments?: ImageAttachment[];
    } = {},

  ): Promise<boolean> {

    const editingMessageId = opts.editMessageId ?? '';

    const editingAttachments = opts.editAttachments ?? [];

    if (!sessionId || getChatTurnController(sessionId)) return false;

    if (editingMessageId === '' && content.trim() === '' && !opts.attachments?.length) return false;

    if (editingMessageId !== '' && content.trim() === '') return false;

    const turnSessionID = sessionId;

    setError(null);

    setSubmitting(true);

    const ac = new AbortController();

    abortRef.current = ac;

    localStreams.current.add(ac);

    registerChatTurnController(turnSessionID, ac);



    let uploadedAttachments: ImageAttachment[] = [];

    try {

      uploadedAttachments = await Promise.all((opts.attachments ?? []).map((file) => uploadChatAttachment(turnSessionID, file)));

    } catch (uploadError) {

      setError((uploadError as Error).message || tr('图片上传失败', 'Image upload failed'));

      setSubmitting(false);

      unregisterChatTurnController(turnSessionID, ac);

      abortRef.current = null;

      return false;

    }

    let expectedToolSeen = !opts.expectedTool;

    let expectedToolFailed = false;



    // Optimistic user bubble; tool cards and final assistant bubble are

    // appended as the SSE stream delivers them. Tool-only assistant

    // turns (content === '' && pending_tool_calls > 0) are intentionally

    // skipped so the UI doesn't fill up with N "思考中" placeholders —

    // a single global indicator at the bottom covers in-flight state.

    const userMessageId = crypto.randomUUID();

    if (editingMessageId === '') {

      setMessages((prev) => [

        ...prev,

        { id: userMessageId, role: 'user', content: opts.displayContent ?? content, attachments: uploadedAttachments, created_at: new Date().toISOString() },

      ]);

    } else {

      // 编辑重发：先丢掉该消息及其后的本地投影，再由 SSE 回传新消息 id。

      setMessages((prev) => {

        const idx = prev.findIndex((m) => m.id === editingMessageId);

        return idx >= 0 ? prev.slice(0, idx) : prev;

      });

    }



    try {

      const callbacks: StreamCallbacks = {

          onUserMessage: (e) => {

            if (activeSessionRef.current !== turnSessionID) return;

            traj.recordUser(e);

            if (!e.message_id) {

              throw new Error('user_message 缺少 message_id');

            }

            // id 已与落库一致时无需替换；不一致则原地换 key，避免整表闪烁

            if (editingMessageId !== '') {

              // 编辑重发：截断后服务端重建用户消息，本地直接追加。

              setMessages((prev) => [

                ...prev,

                { id: e.message_id, role: 'user', content, attachments: editingAttachments, created_at: new Date().toISOString() },

              ]);

            } else {

              setMessages((prev) =>

                prev.map((m) => (m.id === userMessageId ? { ...m, id: e.message_id } : m)),

              );

            }

          },




          onThinkingDelta: (e) => {

            if (activeSessionRef.current !== turnSessionID) return;

            // 本回合未开思考：不入消息列表，避免出现思考气泡

            if (!thinkingEnabledRef.current) return;

            traj.recordDelta(e, 'thinking');

            if (!e.message_id) {

              throw new Error('thinking_delta 缺少 message_id');

            }

            if (typeof e.delta !== 'string') {

              throw new Error('thinking_delta.delta 必须是字符串');

            }

            setMessages((prev) => {

              const idx = prev.findIndex((m) => m.id === e.message_id);

              if (idx >= 0) {

                const next = prev.slice();

                const cur = next[idx];

                next[idx] = {

                  ...cur,

                  content: `${cur.content ?? ''}${e.delta}`,

                  pending: e.partial === true,

                  kind: 'thinking',

                };

                return next;

              }

              return [

                ...prev,

                {

                  id: e.message_id,

                  role: 'assistant',

                  content: e.delta,

                  pending: e.partial === true,

                  kind: 'thinking',

                  // 流式合成卡先记本地首达时刻，refetch 后以服务端为准

                  created_at: new Date().toISOString(),

                },

              ];

            });

          },

          onAssistantDelta: (e) => {

            if (activeSessionRef.current !== turnSessionID) return;

            traj.recordDelta(e, 'assistant');

            if (!e.message_id) {

              throw new Error('assistant_delta 缺少 message_id');

            }

            if (typeof e.delta !== 'string') {

              throw new Error('assistant_delta.delta 必须是字符串');

            }

            // 最优打字机：直接 append SSE 增量，不做前端假动画
            // 新气泡开写即收口其余气泡的 pending（收尾帧会被后端去重跳过，等不到）

            setMessages((prev) => {

              const closed = clearPendingExcept(prev, e.message_id);

              const idx = closed.findIndex((m) => m.id === e.message_id);

              if (idx >= 0) {

                const next = closed.slice();

                const cur = next[idx];

                next[idx] = {

                  ...cur,

                  content: `${cur.content ?? ''}${e.delta}`,

                  pending: e.partial === true,

                };

                return next;

              }

              return [

                ...closed,

                {

                  id: e.message_id,

                  role: 'assistant',

                  content: e.delta,

                  pending: e.partial === true,

                  // 流式合成卡先记本地首达时刻，refetch 后以服务端为准

                  created_at: new Date().toISOString(),

                },

              ];

            });

          },

          onToolStart: (t) => {

            if (activeSessionRef.current !== turnSessionID) return;

            traj.recordToolStart(t);

            // 任务图提交：自动展开右栏看实时拓扑进度
            if (t.name === 'submit_task_graph') {
              setShowGraphWorkbench(true);
            }

            const card: ChatMessage = {

              id: toolCardId(t.tool_call_id),

              role: 'tool',

              kind: 'tool_card',

              // 工具返回前回合未收口：禁点草稿卡的执行按钮；done 时统一清 pending

              pending: true,

              // 流式合成卡先记本地首达时刻，refetch 后以服务端为准

              created_at: new Date().toISOString(),

              tool_call: {

                id: t.tool_call_id,

                name: t.name,

                device_id: t.device_id,

                status: 'pending',

                arguments: t.arguments,

                arguments_raw: t.arguments_raw,

              },

            };

            setMessages((prev) => [...prev, card]);

          },

          onToolEnd: (t) => {

            if (activeSessionRef.current !== turnSessionID) return;

            traj.recordToolEnd(t);

            if (opts.expectedTool && t.name === opts.expectedTool) {

              expectedToolSeen = true;

              expectedToolFailed = !!t.error || t.status === 'error' || t.status === 'timeout';

            }

            const targetId = toolCardId(t.tool_call_id);

            setMessages((prev) =>

              prev.map((m) =>

                m.id === targetId

                  ? {

                      ...m,

                      tool_call: {

                        id: t.tool_call_id,

                        name: t.name,

                        device_id: t.device_id,

                        status: t.status,

                        duration_ms: t.duration_ms,

                        error: t.error,

                        // Preserve args from tool_start; merge in result.

                        arguments: m.tool_call?.arguments ?? t.arguments,

                        arguments_raw: m.tool_call?.arguments_raw ?? t.arguments_raw,

                        result: t.result,

                        result_raw: t.result_raw,

                      },

                    }

                  : m,

              ),

            );

            // 正常流式回合的 run_python 完成时也要刷新 Artifacts 面板，
            // 不能只依赖全局 CHAT_LIVE_EVENT 通道（后台回合才走那里）。
            // 无产出物（只 print）时只刷新、不自动展开。
            if (t.name === 'run_python') {
              setArtifactTick((v) => v + 1);
              if (toolResultHasArtifacts(t.result)) setShowArtifacts(true);
            }

            // submit_task_graph 落库：通知右栏工作台重拉列表并切到新图
            if (t.name === 'submit_task_graph' && t.status === 'success') {
              const newUid = (t.result as { graph_uid?: string } | undefined)?.graph_uid;
              if (newUid) emitChatLive({ type: 'graph_created', graphUid: newUid });
            }

          },

          onArtifactInline: (e) => {

            if (activeSessionRef.current !== turnSessionID) return;

            traj.recordArtifact();

            addInlineArtifact(e);

          },

          onApprovalPending: (a) => {

            if (activeSessionRef.current !== turnSessionID) return;

            // 工具等待人工确认/澄清提问：把 pending 信封写回对应 tool_call_id 的流式卡片。





            const ask = a.kind === 'user_input' ? askDisplayFromArgs(a.arguments) : null;

            const blob = ask
              ? {
                  status: 'pending_input',
                  approval_id: a.approval_id,
                  kind: 'user_input',
                  tool_name: a.tool_name,
                  ...ask,
                }
              : {
                  status: 'pending_approval',
                  approval_id: a.approval_id,
                  kind: a.kind ?? 'cloud_bash',
                  tool_name: a.tool_name,
                  command: a.command,
                  credentials: a.credentials,
                };

            const args = a.arguments ?? (a.command ? { command: a.command } : undefined);

            const toolName = a.tool_name ?? a.kind ?? 'cloud_bash';

            setMessages((prev) => {

              const targetId = a.tool_call_id ? toolCardId(a.tool_call_id) : '';

              const idx = targetId ? prev.findIndex((m) => m.id === targetId) : -1;

              if (idx >= 0) {

                const next = [...prev];

                const m = next[idx];

                next[idx] = {

                  ...m,

                  tool_call: {

                    id: a.tool_call_id,

                    name: m.tool_call?.name ?? toolName,

                    status: 'pending',

                    arguments: m.tool_call?.arguments ?? args,

                    result: blob,

                  },

                };

                return next;

              }

              // 没有可合并的工具卡时，追加独立审批卡。

              return [

                ...prev,

                {

                  id: `approval-${a.approval_id}`,

                  role: 'tool',

                  kind: 'tool_card',

                  // 流式合成卡先记本地首达时刻，refetch 后以服务端为准

                  created_at: new Date().toISOString(),

                  tool_call: {

                    id: a.tool_call_id,

                    name: toolName,

                    status: 'pending',

                    arguments: args,

                    result: blob,

                  },

                },

              ];

            });

          },

          onDone: (reply) => {

            if (activeSessionRef.current !== turnSessionID) return;

            traj.recordDone(reply);

            setReconnectAttempt(0);

            const stats = statsFromDone(reply);

            setMessages((prev) => {

              // done 之后没有任何消息还在写：所有气泡收口 pending，
              // 建议卡随流露出但到这一步才放开点击
              const mapped = clearAllPending(prev);

              if (stats === null) return mapped;

              // 统计挂到本运行最后一条 assistant 正文气泡（done 帧带其 id）

              const targetId = reply?.assistant_message?.id ?? '';

              const target = targetId !== ''

                ? mapped.find((m) => m.id === targetId)

                : [...mapped].reverse().find((m) => m.role === 'assistant' && m.kind !== 'tool_card' && m.kind !== 'thinking');

              if (!target) return mapped;

              return mapped.map((m) => (m.id === target.id ? { ...m, stats } : m));

            });

            invalidateChatSessions();

          },

          onError: (err) => {

            if (activeSessionRef.current !== turnSessionID) return;

            throw err;

          },

          onReconnecting: (attempt) => {
            if (activeSessionRef.current !== turnSessionID) return;
            setReconnectAttempt(attempt);
          },

        };

      if (editingMessageId !== '') {

        await streamEditResend(

          turnSessionID,

          editingMessageId,

          content,

          callbacks,

          {

            thinkingEnabled: opts.thinkingEnabled ?? thinkingEnabledRef.current,

            webSearchEnabled: opts.webSearchEnabled ?? webSearchEnabledRef.current,

            attachmentIds: editingAttachments.map((attachment) => attachment.id),

          },

          ac.signal,

        );

      } else {

        await streamMessage(

          turnSessionID,

          content,

          callbacks,

          {

            mentions,

            provider: selectedModel?.provider,

            model: selectedModel?.model,

            attachmentIds: uploadedAttachments.map((attachment) => attachment.id),

            webSearchEnabled: opts.webSearchEnabled ?? webSearchEnabledRef.current,

            thinkingEnabled: opts.thinkingEnabled ?? thinkingEnabledRef.current,

            locale,

            clientMessageId: userMessageId,

          },

          ac.signal,

        );

      }

      return expectedToolSeen && !expectedToolFailed;

    } catch (err) {

      // Esc / stop aborts the fetch — that's an intentional stop, not an

      // error. Leave the partial conversation as-is (the server persisted it);

      // the history poll reconciles the final state.

      if (ac.signal.aborted || (err as Error).name === 'AbortError') {

        // 手动中断：文本气泡不再流入，按与 turn_done 一致的语义收口为成功（内容已持久化）。
        if (activeSessionRef.current === turnSessionID) traj.finalizeStreamingText('success');

        return false;

      }

      if (activeSessionRef.current !== turnSessionID) return false;

      // 所有失败路径（含 onError 抛出的）在此单点收口文本气泡状态。
      traj.finalizeStreamingText('error');

      const msg = (err as Error).message || tr('请求失败', 'Request failed');

      setError(msg);

      setMessages((prev) => [

        ...prev,

        {

          id: `optimistic-error-${Date.now()}`,

          role: 'assistant',

          content: tr('抱歉，处理消息时出错了。', "Sorry, something went wrong handling that message."),

          pending: false,

        },

      ]);

      return false;

    } finally {

      unregisterChatTurnController(turnSessionID, ac);

      if (activeSessionRef.current === turnSessionID) {

        // 回合结束统一收口 pending：done 路径已清过，这里兜住 error/stop
        // 两条不清 pending 的路径，避免建议卡被 !pending 门长期禁用。
        setMessages((prev) => clearAllPending(prev));

        submittingRef.current = false;

        setSubmitting(false);

      }

      if (abortRef.current === ac) abortRef.current = null;

    }

  }



  // 中断当前回合：显式通知服务端软停止 + abort 本地流，Esc 与中断按钮共用。
  const stopTurn = useCallback(() => {
    if (!sessionId) return;
    void stopSession(sessionId).catch(() => {});
    abortRef.current?.abort();
  }, [sessionId]);

  // Esc interrupts the in-flight turn. The turn is detached from the request

  // ctx server-side (so a refresh doesn't kill it), so we must explicitly tell

  // the server to stop (stopSession) AND abort the local stream for an instant

  // UI. Only acts while a turn is running; ignored otherwise so Esc keeps its

  // normal behavior (closing menus, blurring inputs).

  useEffect(() => {

    function onKey(e: KeyboardEvent) {

      if (e.defaultPrevented || (e.target instanceof Element && e.target.closest('[data-placement="assistant"]'))) return;

      if (e.key !== 'Escape' || !submittingRef.current || !sessionId) return;

      stopTurn();

    }

    window.addEventListener('keydown', onKey);

    return () => window.removeEventListener('keydown', onKey);

  }, [sessionId, stopTurn]);



  function confirmConfigDraft(draft: ConfigDraftResult): Promise<boolean> {

    if (submitting) return Promise.resolve(false);

    const applyTool = configDraftApplyTool(draft);

    const content = buildConfigDraftConfirmMessage(draft, tr);

    return send(content, [], {

      expectedTool: applyTool,

      displayContent: tr('确认创建这条告警规则', 'Confirm creating this alert rule'),

    });

  }



  // 编辑重发：截断该消息及其后的投影，用新正文重跑；后端会同步重建 ADK 历史。
  // 建议问题：直接发送，不填入输入框（输入框不留问题文字）
  const useSuggestion = (text: string) => {
    void send(text, [], {});
  };

  // 建议组只在最新一条回答上可点：会话推进后历史建议整组失效
  const latestAssistantId = (() => {
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      const m = messages[i];
      if (m.role === 'assistant' && m.kind !== 'thinking' && m.kind !== 'tool_card') return m.id;
    }
    return '';
  })();

  function editResend(message: ChatMessage, content: string) {
    void send(content, [], {
      editMessageId: message.id,
      editAttachments: message.attachments,
      displayContent: content,
    });
  }

  // 重新生成：以这条用户消息为锚点原样重发，截断它之后的回答。
  function regenerate(userMessage: ChatMessage) {
    if (userMessage.role !== 'user') throw new Error('只能对用户消息重新生成');
    editResend(userMessage, userMessage.content ?? '');
  }

  // 分叉：复制到这条用户消息为止的前缀到新会话，并切过去继续。
  function forkFrom(message: ChatMessage) {
    if (!sessionId) throw new Error('会话尚未就绪');
    void forkSession(sessionId, message.id)
      .then((forked) => {
        invalidateChatSessions();
        navigate(`/chat/${forked.id}`);
      })
      .catch((e: unknown) => {
        setError(errorText(e));
      });
  }

  function ThinkingIndicator() {

    return (

      <div className="flex items-center gap-2 text-[11px] text-zinc-600">

        <span className="inline-flex gap-0.5">

          <span className="inline-block h-1 w-1 animate-pulse-dot rounded-full bg-zinc-500" style={{ animationDelay: '0s' }} />

          <span className="inline-block h-1 w-1 animate-pulse-dot rounded-full bg-zinc-500" style={{ animationDelay: '0.2s' }} />

          <span className="inline-block h-1 w-1 animate-pulse-dot rounded-full bg-zinc-500" style={{ animationDelay: '0.4s' }} />

        </span>

        <span>{reconnectAttempt > 0
          ? tr('连接中断，正在恢复…', 'Connection lost, reconnecting…')
          : tr('正在分析…', 'Analyzing…')}</span>

        <span className="text-zinc-700">·</span>

        <kbd className="rounded border border-zinc-700 px-1 text-[10px] text-zinc-500">Esc</kbd>

        <span className="text-zinc-600">{tr('停止', 'stop')}</span>

      </div>

    );

  }



  // toolCardId picks a synthetic message id for a streaming tool card.

  // Backend ids are UUIDs; we prefix the tool_call_id to keep cards

  // distinct from real message rows even when both happen to be UUID.

  function toolCardId(toolCallId: string): string {

    return `tool-card-${toolCallId}`;

  }



  // approvalCardMessage rebuilds a pending tool approval (from the

  // inbox) into the same synthetic tool card the live SSE path renders, so a

  // user who refreshed mid-wait still sees approve/reject. PendingApprovalCard

  // self-reconciles via getApproval, so a since-decided one resolves cleanly.

  function approvalCardMessage(a: Approval): ChatMessage {

    let command = '';

    let toolName = a.kind || 'cloud_bash';

    let credentials: string[] = [];

    try {

      const p = JSON.parse(a.payload) as { command?: string; credentials?: string[]; tool_name?: string; summary?: string };

      command = p.command ?? p.summary ?? '';

      toolName = p.tool_name ?? toolName;

      credentials = Array.isArray(p.credentials) ? p.credentials.filter(Boolean) : [];

    } catch {

      /* payload not JSON — card recovers command via getApproval on mount */

    }

    return {

      id: `approval-${a.id}`,

      role: 'tool',

      kind: 'tool_card',

      // 审批单自带创建时刻，直接用作时间线刻度

      created_at: a.created_at,

      tool_call: {

        id: a.id,

        name: toolName,

        status: 'pending',

        arguments: command ? { command } : undefined,

        result: { status: 'pending_approval', approval_id: a.id, kind: a.kind, tool_name: toolName, command, credentials },

      },

    };

  }



  // True while an approval card is on screen awaiting the user's

  // decision (its tool card still carries the synthetic pending_approval

  // blob). Once the user decides, the blob survives until tool_end, so

  // decidedApprovals marks it resolved and the normal thinking indicator resumes.

  const awaitingApproval =

    submitting &&

    messages.some((m) => {

      if (m.kind !== 'tool_card') return false;

      const result = m.tool_call?.result;

      if (result == null || typeof result !== 'object') return false;

      const blob = result as { status?: string; approval_id?: string };

      if (blob.status !== 'pending_approval') return false;

      return !(typeof blob.approval_id === 'string' && decidedApprovals.has(blob.approval_id));

    });


  // 折叠只影响渲染：hiddenCount 是被折叠的早期消息条数。
  const hiddenCount = collapsedMessageCount(messages.length, showAllHistory);

  const renderedMessages = hiddenCount > 0 ? messages.slice(hiddenCount) : messages;

  useAssistantPage('完整会话', 'Conversation', {

    session_id: sessionId,

    agent: sessionAgentID,

    message_count: messages.length,

    generating: submitting,

  });



  return (

    <>

    <main className="flex flex-1 flex-row overflow-hidden">

      {/* Tabs 只包消息列：视图切换与页头共用分隔线 */}
      <Tabs value={view} onValueChange={(next) => setView(next as ThreadView)} className="contents">

      <div className="flex min-w-0 flex-1 flex-col overflow-hidden">

        <PageHeader

          className="px-6 py-3"

          title={<span className="block truncate">{sessionTitle || tr('会话', 'Session')}</span>}

          subtitle={

            <span className="flex items-center gap-2">

              <AgentBadge
                agentId={sessionAgentID}
                label={agents.find((a) => a.name === sessionAgentID)?.display_name}
                size="sm"
              />

              <span className="font-sans">#{sessionId}</span>

            </span>

          }

          navigation={
            <TabsList aria-label={tr('会话视图', 'Conversation views')}>
              <TabsTrigger value="chat">{tr('对话', 'Chat')}</TabsTrigger>
              <TabsTrigger value="trajectory">{tr('运行轨迹', 'Trajectory')}</TabsTrigger>
            </TabsList>
          }

          actions={

            !isViewer && sessionId ? (

              <div className="flex flex-wrap items-center gap-1.5">

                <RowAction

                  icon={Download}

                  onClick={() => {

                    void (async () => {

                      const md = await exportSession(sessionId, 'markdown');

                      const blob = new Blob([md], { type: 'text/markdown;charset=utf-8' });

                      const url = URL.createObjectURL(blob);

                      const a = document.createElement('a');

                      a.href = url;

                      a.download = `${sessionTitle || 'session'}.md`;

                      a.click();

                      URL.revokeObjectURL(url);

                    })();

                  }}

                >

                  {tr('导出', 'Export')}

                </RowAction>

                <RowAction

                  icon={PanelRight}

                  onClick={() => setShowArtifacts((v) => !v)}

                  aria-pressed={showArtifacts}

                >

                  {tr('产出物', 'Artifacts')}

                </RowAction>

                <RowAction

                  icon={GitBranch}

                  onClick={() => setShowGraphWorkbench(!showGraphWorkbench)}

                  aria-pressed={showGraphWorkbench}

                >

                  {tr('任务图', 'Task graph')}

                </RowAction>

                <RowAction

                  icon={Share2}

                  onClick={() => setShareOpen(true)}

                >

                  {tr('分享', 'Share')}

                </RowAction>

              </div>

            ) : undefined

          }

/>

        {view === 'trajectory' ? (
          <div className="min-h-0 flex-1">
            <TrajectoryView events={traj.events} />
          </div>
        ) : (

        <div ref={scrollerRef} onScroll={onScrollerScroll} className="flex-1 overflow-y-auto">

          <div className="mx-auto flex w-full max-w-3xl flex-col gap-5 px-6 py-8">

            {!loading && messages.length > COLLAPSE_THRESHOLD ? (

              <div className="flex items-center justify-center">

                <button

                  type="button"

                  aria-expanded={showAllHistory}

                  onClick={() => setShowAllHistory((v) => !v)}

                  className="rounded-full border border-zinc-800 bg-zinc-900/70 px-3 py-1 text-[11px] text-zinc-400 transition-colors hover:border-zinc-700 hover:text-zinc-200"

                >

                  {showAllHistory
                    ? tr('收起较早消息', 'Collapse earlier messages')
                    : tr(`展开更早的 ${hiddenCount} 条消息`, `Show ${hiddenCount} earlier messages`)}

                </button>

              </div>

            ) : null}

            {loading ? (

              <div className="text-center text-sm text-zinc-500">{tr('加载中…', 'Loading…')}</div>

            ) : messages.length === 0 ? (

              <div className="text-center text-sm text-zinc-500">{tr('这是一个新的会话，发条消息试试。', "This is a new session — try sending a message.")}</div>

            ) : (

              renderedMessages.map((m) => (

                <div
                  key={m.id}
                  id={`msg-${m.id}`}
                  className={cn(
                    'rounded-lg transition-shadow',
                    highlightedId === m.id ? 'ring-2 ring-indigo-400/70 bg-indigo-400/5' : '',
                  )}
                >
                  <MessageBubble

                    message={m}

                    sessionId={sessionId}

                    actionsDisabled={submitting || execBusy}

                    followupsActive={!isViewer && m.id === latestAssistantId}

                    onUseSuggestion={isViewer ? undefined : useSuggestion}

                    onLocate={isViewer ? undefined : locateInGraphWorkbench}

                    onLocatePlan={isViewer ? undefined : locateInGraphWorkbench}

                    findingCount={findingCount}

                    inlineArtifacts={inlineArtifacts[m.id]}

                    thinkingDurationMs={m.kind === 'thinking' && m.id ? thinkingDurationByMessage.get(m.id) : undefined}

                    onRegenerate={isViewer ? undefined : regenerate}

                    onFork={isViewer ? undefined : forkFrom}

                    onEditResend={isViewer ? undefined : editResend}

                    onConfirmConfigDraft={isViewer ? undefined : confirmConfigDraft}

                  />
                </div>

              ))
            )}

            {(submitting || execBusy) &&

              (awaitingApproval ? (

                // 回合在等人工确认，显示「等待确认」而不是思考中。

                <div className="flex items-center gap-2 text-[11px] text-zinc-600">

                  <span>{tr('等待你确认…', 'Waiting for your confirmation…')}</span>

                </div>

              ) : (

                <ThinkingIndicator />

              ))}

            {error && (

              <ErrorBanner>

                {error}

              </ErrorBanner>

            )}

          </div>

        </div>

        )}

        {/* 运行轨迹是只读投影：隐藏输入区，避免把轨迹当成可对话的界面 */}
        {view === 'chat' && (
        <div className="bg-zinc-950/80 px-6 py-4">

          <div className="mx-auto w-full max-w-3xl space-y-2">

            {isViewer && (

              <div

                role="status"

                className="rounded-lg border border-warn/40 bg-warn/10 px-3 py-1.5 text-[11px] text-warn"

              >

                {tr(

                  '只读账号：可以提问，但 AI 只能调只读工具（不会改任何东西）',

                  'Viewer account: you can ask questions, but the AI only runs read-only tools (no side effects).',

                )}

              </div>

            )}

            <MessageQueue
              items={queueItems}
              onRemove={(id) => void removeQueueItem(id)}
              onInterject={(id) => void interjectItem(id)}
              onUpdate={(id, content) => void updateItem(id, content)}
              busyId={removingQueueId}
              canInterject={submitting}
            />

            <ChatInput

              value={draft}

              onChange={setDraft}

              onSubmit={(p: SubmitPayload) => {

                setDraft('');

                void send(p.text, p.mentions, { attachments: p.attachments });

              }}

              // 回答中保持输入框/工具栏可编辑，仅发送按钮切到排队三态。
              // execBusy（计划/排查执行锁）仍沿用只读禁用，不被新三态影响。
              busy={submitting}

              onQueue={(p: SubmitPayload) => {

                setDraft('');

                void enqueue(p);

              }}

              onStop={stopTurn}

              allowAttachments

              disabled={execBusy}

              autoFocus

              placeholder={tr('继续聊…  Shift+Enter 换行', 'Continue the conversation… Shift+Enter for newline')}

              providers={providers}

              selectedModel={selectedModel}

              onModelChange={(model) => void handleSessionModelChange(model)}

              webSearchEnabled={webSearchEnabled}

              onWebSearchToggle={handleWebSearchToggle}

              thinkingEnabled={thinkingEnabled}

              onThinkingToggle={handleThinkingToggle}

              agents={agents}

              selectedAgentId={sessionAgentID ?? null}

              onAgentChange={(id) => void handleSessionAgentChange(id)}

            />

          </div>

        </div>
        )}

      </div>

      {showGraphWorkbench && sessionId && (
        <TaskGraphWorkbench
          sessionId={sessionId}
          locate={graphLocate}
          onClose={() => setShowGraphWorkbench(false)}
        />
      )}

      {showArtifacts && sessionId && (

        <ArtifactsPanel

          sessionId={sessionId}

          refreshTick={artifactTick}

          onClose={() => setShowArtifacts(false)}

        />

      )}

      </Tabs>

      </main>

      <ShareSessionDialog

        open={shareOpen}

        sessionId={sessionId}

        onClose={() => setShareOpen(false)}

      />

    </>

  );

}
