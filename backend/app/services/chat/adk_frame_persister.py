"""ADK SSE 帧落库器：把流式帧写成聊天消息 / 审批单。

从 chat_service.py 拆出，聊天流与审批恢复共用同一套落库口径。
依赖 chat_service 的少量共享 helper 以模块属性方式在调用时取，
避免从 chat_service 顶层 from-import 形成导入环。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.adk_runtime.stream_bridge import SseFrame
from app.models.artifact import Artifact
from app.services.chat import approval_service, artifact_service, chat_service, message_sources
from app.services.observability import observation_service
from app.tools.user_input import coerce_ask_display

logger = logging.getLogger(__name__)


class AdkFramePersister:
    """把 ADK SSE 帧落到聊天消息 / 审批单；聊天流与审批恢复共用。"""

    def __init__(
        self,
        db: AsyncSession,
        session_id: str,
        *,
        trace_id: str,
        turn_context: dict | None = None,
        is_interject: Callable[[], bool] | None = None,
    ) -> None:
        self._db = db
        self._session_id = session_id
        # 本回合 Trace：工具/技能调用要挂到同一条观测记录上
        self._trace_id = trace_id
        # 按 message_id 分段落库，保持与 SSE 时间线一致；
        # 思考段（kind=thinking）与正文段同款缓冲，历史回放要能看到思考过程
        self._assistant_segments: dict[str, list[str]] = {}
        self._current_assistant_id: str | None = None
        self._current_assistant_key: str | None = None
        # 最后一个落库的正文分段 key：done 帧 assistant_message.id 需与之对齐，
        # 否则前端拿无后缀的 buf id 找不到落库气泡（stats 挂错/丢失）。
        self._last_persisted_assistant_key: str | None = None
        self._thinking_segments: dict[str, list[str]] = {}
        # 当前正在缓冲的思考段 key（含 ~N），与 _current_assistant_key 对称；
        # 思考段结束帧据此回写权威分段 id，不再从已落库集合里猜。
        self._current_thinking_key: str | None = None
        self._current_thinking_id: str | None = None
        # 每段思考最后一个 elapsed_ms（后端 monotonic，与轨迹账本同口径），按落库
        # segment_key 存（含 ~N），flush 时写进 thinking 行的 stats_json。
        self._thinking_elapsed_ms: dict[str, int] = {}
        # (kind, message_id) 首次到达顺序：跨类型刷库时按此序落行，时间线不乱序
        self._segment_order: list[tuple[str, str]] = []
        # 已落库的行 id：同一 message_id 跨边界再到达时换后缀行，防主键撞车丢文本
        self._written_ids: set[str] = set()
        # base id → 最近落库的分段 key（含 ~N）。段结束帧到达时该段可能已被
        # 工具边界 flush，据此确定回写权威 key，不从无序集合里猜。
        self._last_flushed_key_by_base: dict[str, str] = {}
        # 本回合实际使用的模型上下文；审批恢复必须沿用它
        self._turn_context: dict | None = turn_context
        # 插话打断：done 帧带 interrupted 时打标记；同时持有 is_interject 供段落
        # 提前 flush 时判定（中断信号可能在 done 前到达、缓冲已落库则 done 标记不到）。
        # 用 is_interject 而非 abort_signal：停止也置 abort_signal，但不该标「已打断」。
        self._interrupted: bool = False
        self._is_interject: Callable[[], bool] | None = is_interject
        # 本回合 run_python 落库的产出物，按出现顺序保留；正文检测到 [[图:]] 时按标题匹配发内联帧。
        self._inline_artifacts: list[dict] = []
        # 跨 assistant_delta 累积的正文，用于检测可能被 delta 切分的锚点。
        self._anchor_scan_buffer: str = ""
        self._anchor_scan_message_id: str | None = None
        # 已发过内联帧的锚点关键词，避免终包回放时重复发帧（一图一锚点）。
        self._emitted_anchors: set[str] = set()
        # 本回合检索命中、被回答引用的来源；tool_end 时收口累积，done 时写最后一条正文行。
        # 用 key 去重保序，前端 [n] 角标即指向此列表下标 +1。
        self._sources: list[dict] = []
        self._source_keys: set[str] = set()
        # persist 之外待发的补充帧（artifact_inline），由生成器 drain 后按序下发。
        self._extra_frames: list[SseFrame] = []

    def _cache_inline_artifacts(self, saved: list[Artifact]) -> None:
        """缓存本回合 run_python 产出物，供正文锚点匹配后发内联帧。"""

        if not saved:
            return
        self._inline_artifacts.extend(
            {
                "id": row.id,
                "kind": row.kind,
                "title": row.title,
                "mime": row.mime,
                "payload": json.loads(row.payload_json) if row.payload_json else None,
                "file_name": row.file_name,
                "size": len(row.data_bytes) if row.data_bytes else 0,
                "tool_call_id": row.tool_call_id,
            }
            for row in saved
        )

    def _emit_anchored_artifacts(self, message_id: str) -> None:
        """扫描累积正文里新出现的完整锚点，命中产出物则排入 artifact_inline 帧。"""

        if not self._inline_artifacts:
            # 没有本回合产出物时不必扫描，锚点原文保留在正文即可
            return
        for match in chat_service._ANCHOR_RE.finditer(self._anchor_scan_buffer):
            keyword = (match.group(1) or "").strip()
            if keyword == "" or keyword in self._emitted_anchors:
                continue
            found = next(
                (
                    item
                    for item in self._inline_artifacts
                    if chat_service._keyword_matches_artifact(keyword, item["title"])
                ),
                None,
            )
            if found is None:
                continue
            self._emitted_anchors.add(keyword)
            self._extra_frames.append(
                SseFrame(
                    event="artifact_inline",
                    data={
                        "message_id": message_id,
                        "tool_call_id": found["tool_call_id"],
                        "anchor": keyword,
                        "artifact": {
                            key: found[key]
                            for key in (
                                "id",
                                "kind",
                                "title",
                                "mime",
                                "payload",
                                "file_name",
                                "size",
                            )
                        },
                    },
                )
            )
            logger.info(
                "图表锚点命中，推送内联帧 session_id=%s message_id=%s anchor=%s artifact_id=%s title=%s",
                self._session_id,
                message_id,
                keyword,
                found["id"],
                found["title"],
            )

    def drain_extra_frames(self) -> list[SseFrame]:
        """取走并清空本帧派生出的补充帧（artifact_inline）。"""

        frames = self._extra_frames
        self._extra_frames = []
        return frames

    async def _terminal_snapshot(self) -> list[dict]:
        """构造 done/error 的权威终态快照：复用 getMessages 同款 wire 形状与 seq 排序。

        前端收到后据此一次性重建账本，不再依赖逐帧 delta 累积。
        这是消除「实时帧 + 历史 seed 两套数据硬拼」导致重复轮次 / 残留进行中的
        后端收口点：快照取自本会话全部已落库消息（含所有历史轮次），形状与
        getMessages 完全一致，因此实时收口与刷新回放得到同一份账本。
        """
        rows = await chat_service.list_messages(self._db, self._session_id)
        return await chat_service.messages_to_wire(self._db, rows)

    def _buffer_delta(self, kind: str, message_id: str, delta: str) -> str:
        """缓冲正文/思考增量，返回本段实际行 id；首次到达记序保证跨类型落库顺序。"""

        segments = (
            self._thinking_segments if kind == "thinking" else self._assistant_segments
        )
        key = message_id
        if key in self._written_ids:
            n = 2
            while f"{message_id}~{n}" in self._written_ids:
                n += 1
            key = f"{message_id}~{n}"
        bucket = segments.get(key)
        if bucket is None:
            bucket = []
            segments[key] = bucket
            self._segment_order.append((kind, key))
        bucket.append(delta)
        return key

    async def _flush_segment(
        self, kind: str, message_id: str, stats: dict | None = None
    ) -> None:
        segments = (
            self._thinking_segments if kind == "thinking" else self._assistant_segments
        )
        parts = segments.pop(message_id, None)
        if parts is None or len(parts) == 0:
            return
        content = "".join(parts)
        logger.debug(
            "落库 %s session_id=%s message_id=%s content_len=%s",
            "思考段" if kind == "thinking" else "助理正文",
            self._session_id,
            message_id,
            len(content),
        )
        self._written_ids.add(message_id)
        # 记录 base id → 最近落库 key，供段结束帧（可能晚于工具边界 flush）确定回写。
        # 分段 key 形如 base 或 base~N，split 取 base 即原始 message_id。
        self._last_flushed_key_by_base[message_id.split("~", 1)[0]] = message_id
        if kind == "message":
            # 记住最后落库的正文分段 key，done 帧据此对齐 assistant_message.id
            self._last_persisted_assistant_key = message_id
        elif kind == "thinking" and message_id in self._thinking_elapsed_ms:
            # 思考段耗时取末帧 elapsed_ms（后端 monotonic，与轨迹账本同口径）；
            # 用独立 key，避免与正文回答统计 duration_ms 混淆。无 elapsed_ms 则保持 NULL。
            stats = {"thinking_duration_ms": self._thinking_elapsed_ms.pop(message_id)}
        # 只有插话标「已打断」；停止置了 abort_signal 但语义是 stopped，不能混。
        interrupted = self._interrupted or (
            self._is_interject is not None and self._is_interject()
        )
        if interrupted:
            logger.info(
                "落库被打断的半句 session_id=%s message_id=%s kind=%s done标记=%s 插话判定=%s",
                self._session_id,
                message_id,
                kind,
                self._interrupted,
                self._is_interject() if self._is_interject is not None else None,
            )
        await chat_service._add_message(
            self._db,
            message_id=message_id,
            session_id=self._session_id,
            role="assistant",
            kind="thinking" if kind == "thinking" else "message",
            content=content,
            tool_call=None,
            stats=stats,
            interrupted=interrupted,
        )

    async def _flush_all(
        self, *, stats_for: str | None = None, stats: dict | None = None
    ) -> None:
        """按到达顺序落库全部缓冲段；回合统计只挂 stats_for 对应的正文段。"""

        order = self._segment_order
        self._segment_order = []
        self._current_assistant_id = None
        self._current_assistant_key = None
        self._current_thinking_id = None
        self._current_thinking_key = None
        for kind, message_id in order:
            await self._flush_segment(
                kind,
                message_id,
                stats if (kind == "message" and message_id == stats_for) else None,
            )

    async def persist(self, frame: SseFrame) -> SseFrame:
        """落库单帧，并返回要下发给前端的帧（解释器产出物落库后补全结果）。"""

        if frame.event == "tool_intent":
            # 先落此前缓冲的正文/思考，意图行不能插到它们前面
            await self._flush_all()
            await chat_service._add_message(
                self._db,
                message_id=frame.data["message_id"],
                session_id=self._session_id,
                role="assistant",
                kind="tool_intent",
                content=frame.data["content"],
                tool_call=None,
            )
            return frame
        if frame.event == "tool_start":
            # 工具卡落库前先刷出已到正文/思考，避免轮询后它们跑到卡片下面
            await self._flush_all()
            # 与前端 toolCardId(`tool-card-${tool_call_id}`) 保持同一 id
            tool_call_id = frame.data["tool_call_id"]
            await observation_service.record_tool_start(
                trace_id=self._trace_id,
                tool_call_id=tool_call_id,
                name=frame.data["name"],
                arguments=json.dumps(frame.data["arguments"], ensure_ascii=False),
            )
            await chat_service._add_message(
                self._db,
                message_id=f"tool-card-{tool_call_id}",
                session_id=self._session_id,
                role="tool",
                kind="tool_card",
                content=None,
                tool_call={
                    "id": tool_call_id,
                    "name": frame.data["name"],
                    "status": frame.data["status"],
                    "arguments": frame.data["arguments"],
                },
            )
            return frame
        if frame.event == "tool_end":
            await self._flush_all()
            duration_ms = frame.data["duration_ms"]
            if not isinstance(duration_ms, int):
                raise TypeError("tool_end.duration_ms 必须是 int")
            logger.info(
                "工具调用完成 session_id=%s tool=%s tool_call_id=%s status=%s duration_ms=%s",
                self._session_id,
                frame.data["name"],
                frame.data["tool_call_id"],
                frame.data["status"],
                duration_ms,
            )
            raw_status = frame.data["status"]
            if raw_status not in ("success", "error"):
                raise ValueError(f"tool_end.status 非法: {raw_status}")
            await observation_service.record_tool_end(
                trace_id=self._trace_id,
                tool_call_id=frame.data["tool_call_id"],
                name=frame.data["name"],
                status=(
                    observation_service.STATUS_OK
                    if raw_status == "success"
                    else observation_service.STATUS_ERROR
                ),
                duration_ms=duration_ms,
                error=frame.data["error"],
                result_chars=observation_service.count_result_chars(frame.data["result"]),
            )
            # 代码解释器等工具的产出物在 tool_end 时落库：
            # 完整 payload 走进程内暂存（工具侧 remember_pending），落库后把
            # 含 artifact id/payload 的瘦身载荷写回 tool_card，并随本帧下发前端，
            # 使实时会话与历史回放看到同一份可渲染数据。
            result = frame.data["result"]
            # 检索命中在本回合累积，done 时统一写最后一条正文行；非检索工具抽取为空。
            for source in message_sources.extract_sources(frame.data["name"], result):
                if source["key"] in self._source_keys:
                    continue
                self._source_keys.add(source["key"])
                self._sources.append(source)
            artifacts_update: dict | None = None
            artifact_error: str | None = None
            if frame.data["name"] == "run_python" and isinstance(result, dict):
                try:
                    saved = await artifact_service.save_from_tool_result(
                        self._db,
                        session_id=self._session_id,
                        tool_call_id=frame.data["tool_call_id"],
                        tool_name=frame.data["name"],
                    )
                except Exception as exc:  # noqa: BLE001 — 产出物失败不能拖垮整条消息流
                    logger.exception(
                        "Artifact 落库失败 session_id=%s tool_call_id=%s",
                        self._session_id,
                        frame.data["tool_call_id"],
                    )
                    artifact_error = f"产出物保存失败: {exc}"
                    result = {**result, "artifact_error": artifact_error}
                else:
                    if saved:
                        artifacts_update = artifact_service.tool_result_update(saved)
                        result = {**result, **artifacts_update}
                        self._cache_inline_artifacts(saved)
            await chat_service._update_tool_card(
                self._db,
                session_id=self._session_id,
                tool_call_id=frame.data["tool_call_id"],
                patch={
                    "status": frame.data["status"],
                    "result": result,
                    "duration_ms": duration_ms,
                    "error": frame.data["error"],
                },
            )
            if artifacts_update is not None or artifact_error is not None:
                return SseFrame(event=frame.event, data={**frame.data, "result": result})
            return frame
        if frame.event == "approval_pending":
            await self._flush_all()
            arguments = frame.data["arguments"]
            if not isinstance(arguments, dict):
                raise TypeError("approval_pending.arguments 必须是 dict")
            command = frame.data["command"]
            if not isinstance(command, str):
                raise TypeError("approval_pending.command 必须是 str")
            approval = await approval_service.create_pending_approval(
                self._db,
                session_id=self._session_id,
                confirmation_fc_id=frame.data["confirmation_fc_id"],
                tool_call_id=frame.data["tool_call_id"],
                tool_name=frame.data["tool_name"],
                hint=command,
                arguments=arguments,
                trace_id=self._trace_id,
                turn_context=self._turn_context,
                kind=frame.data["kind"],
            )
            if frame.data["kind"] == "user_input":
                # 澄清提问卡：把提问规格写进信封，历史回放可原样重渲染
                pending_result = {
                    "status": "pending_input",
                    "approval_id": approval.id,
                    "kind": "user_input",
                    "tool_name": frame.data["tool_name"],
                    **coerce_ask_display(arguments),
                }
            else:
                pending_result = {
                    "status": "pending_approval",
                    "approval_id": approval.id,
                    "kind": frame.data["kind"],
                    "tool_name": frame.data["tool_name"],
                    "command": command,
                }
            try:
                await chat_service._update_tool_card(
                    self._db,
                    session_id=self._session_id,
                    tool_call_id=frame.data["tool_call_id"],
                    patch={"status": "pending", "result": pending_result},
                )
            except LookupError:
                await chat_service._add_message(
                    self._db,
                    message_id=f"tool-card-{frame.data['tool_call_id']}",
                    session_id=self._session_id,
                    role="tool",
                    kind="tool_card",
                    content=None,
                    tool_call={
                        "id": frame.data["tool_call_id"],
                        "name": frame.data["tool_name"],
                        "status": "pending",
                        "arguments": arguments,
                        "result": pending_result,
                    },
                )
            return frame
        if frame.event == "assistant_delta":
            message_id = frame.data["message_id"]
            if not isinstance(message_id, str) or message_id == "":
                raise ValueError("assistant_delta 缺少 message_id")
            delta = frame.data["delta"]
            if not isinstance(delta, str):
                raise TypeError("assistant_delta.delta 必须是 str")
            if delta == "" and frame.data.get("final") is True:
                # 段结束帧（delta=""、final=true）是纯控制信号：只把权威落库分段 key
                # 回写给前端按段收口，不触发落库。落库统一由 done/error 与段切换时的
                # _flush_all 负责——终态统计依赖 _current_assistant_key，若在此处提前
                # flush 会把统计归属指针清空，导致正文耗时/token 丢失。
                # 段可能已被工具边界的 flush 落库（此时缓冲 key 已清空），
                # 用 base id 查最近落库 key——确定映射，不从无序集合猜。
                seg_key = self._current_assistant_key or self._last_flushed_key_by_base.get(message_id)
                if seg_key is None:
                    raise ValueError(f"assistant 段结束帧无对应段 message_id={message_id}")
                return SseFrame(
                    event=frame.event,
                    data={**frame.data, "message_id": seg_key},
                )
            if message_id != self._current_assistant_id:
                # 新段开写：先按到达顺序落库此前缓冲的段（含思考段）
                await self._flush_all()
                self._current_assistant_id = message_id
                # 锚点是单条正文气泡内的位置标记，换气泡重置扫描状态
                self._anchor_scan_buffer = ""
                self._anchor_scan_message_id = None
                self._emitted_anchors = set()
            # 分段 key（落库行 id）与 _current_assistant_key 同源；后者供 done 挂统计。
            segment_key = self._buffer_delta("message", message_id, delta)
            self._current_assistant_key = segment_key
            if self._anchor_scan_message_id is None:
                self._anchor_scan_message_id = message_id
            self._anchor_scan_buffer += delta
            # artifact_inline 与正文气泡用同一分段 id，锚点图表才能定位到对应气泡
            self._emit_anchored_artifacts(segment_key)
            # 分段 key（落库行 id）写回下发帧，前端实时/历史/轨迹三方 id 统一；
            # _current_assistant_id 仍存原始 id，段切换检测不受影响。
            return SseFrame(
                event=frame.event,
                data={**frame.data, "message_id": segment_key},
            )
        if frame.event == "thinking_delta":
            message_id = frame.data["message_id"]
            if not isinstance(message_id, str) or message_id == "":
                raise ValueError("thinking_delta 缺少 message_id")
            delta = frame.data["delta"]
            if not isinstance(delta, str):
                raise TypeError("thinking_delta.delta 必须是 str")
            if delta == "" and frame.data.get("final") is True:
                # 同正文：段结束帧只回写权威分段 key，不触发落库（统计由终态统一收口）。
                # 段可能已被工具边界 flush，用 base id 查最近落库 key（确定映射）。
                seg_key = self._current_thinking_key or self._last_flushed_key_by_base.get(message_id)
                if seg_key is None:
                    raise ValueError(f"思考段结束帧无对应段 message_id={message_id}")
                # 思考耗时以本帧 elapsed_ms 定格（比末个 partial 更准）；仅在段仍缓冲
                # 时有效——已 flush 的段统计已落库，不重复写。
                elapsed_ms = frame.data.get("elapsed_ms")
                if isinstance(elapsed_ms, int) and self._current_thinking_key is not None:
                    self._thinking_elapsed_ms[seg_key] = elapsed_ms
                return SseFrame(
                    event=frame.event,
                    data={**frame.data, "message_id": seg_key},
                )
            if message_id != self._current_thinking_id:
                await self._flush_all()
                self._current_thinking_id = message_id
            segment_key = self._buffer_delta("thinking", message_id, delta)
            self._current_thinking_key = segment_key
            # 记录本段末帧 elapsed_ms（后端 monotonic，与轨迹账本同口径），
            # flush 时写进 thinking 行 stats_json，供刷新后 seed 恢复 recorder。
            elapsed_ms = frame.data.get("elapsed_ms")
            if isinstance(elapsed_ms, int):  # 含 0，不可用真值判断
                self._thinking_elapsed_ms[segment_key] = elapsed_ms
            # 与正文同理：下发帧带落库分段 id，前端实时与 seed 去重 key 一致
            return SseFrame(
                event=frame.event,
                data={**frame.data, "message_id": segment_key},
            )
        if frame.event in ("done", "error"):
            # 终态帧统一收口：正常 done、停止合成的 done、ADK error 都在此 flush 缓冲正文。
            # 落库不能绑定在"某个特定帧经过 persister"，否则停止/错误路径绕过时正文丢失。
            data = frame.data if isinstance(frame.data, dict) else {}
            self._interrupted = bool(data.get("interrupted"))
            # 运行统计（耗时 / token）只挂正常 done；缺失键不写，禁止假 0
            stats: dict = {}
            if frame.event == "done":
                duration_ms = data.get("duration_ms")
                if isinstance(duration_ms, int):
                    stats["duration_ms"] = duration_ms
                usage = data.get("usage")
                if isinstance(usage, dict):
                    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                        value = usage.get(key)
                        if isinstance(value, int):
                            stats[key] = value
            await self._flush_all(
                stats_for=self._current_assistant_key,
                stats=stats if stats else None,
            )
            if self._assistant_segments or self._thinking_segments:
                raise RuntimeError(
                    "终态帧时仍有未落库正文/思考段"
                    f" assistant={list(self._assistant_segments)} thinking={list(self._thinking_segments)}"
                )
            # 本回合检索来源写最后一条正文行：此时所有 tool_end 已到达、正文已落库、
            # 快照尚未生成；写完快照自然带上，实时收口与刷新回放一致。无引用则不写（保持 NULL）。
            if self._sources and self._last_persisted_assistant_key is not None:
                await chat_service.set_message_sources(
                    self._db,
                    message_id=self._last_persisted_assistant_key,
                    sources=self._sources,
                )
            # 权威终态快照：所有消息此刻均已落库（上面 flush 完且每帧写入都 commit），
            # 取 getMessages 同款 wire 列表随终态帧下发。前端据此一次性重建账本，
            # 彻底摆脱「逐帧累积 + refetch seed 硬拼去重」的暂态错乱。
            snapshot = await self._terminal_snapshot()
            out_data = {**frame.data, "messages": snapshot}
            # done 的 assistant_message.id 与最后落库的正文分段 key 对齐，
            # 否则前端按 id 挂 stats 时找不到气泡。仅在有正文落库时替换。
            if (
                isinstance(data.get("assistant_message"), dict)
                and self._last_persisted_assistant_key is not None
            ):
                assistant_message = dict(data["assistant_message"])
                assistant_message["id"] = self._last_persisted_assistant_key
                out_data["assistant_message"] = assistant_message
            return SseFrame(event=frame.event, data=out_data)
        return frame
