"""任务图事件总线：按 graph_uid 缓冲 + 多订阅者，支持断线重连补发。

一次图运行的节点进度要能被多个订阅者接续看到（右栏工作台重连、对话页各连各的流）。
订阅方连上来时先补发已发生事件，再挂队列收后续事件，画面不缺步骤。
终态 graph_finished 关闭通道、回收缓冲。

底层 Redis Stream 跨进程广播，公开接口由通用 EventBus 提供；本模块只声明领域参数。
"""

from __future__ import annotations

from app.services.eventbus.redis_stream import EventBus

# 只有终态事件才关闭通道；汇总 delta 等后续事件仍在同一条流里。
TERMINAL_EVENTS = ("graph_finished",)


class TaskGraphEventBus(EventBus):
    """按 graph_uid 索引的运行事件总线（Redis Stream 承载）。"""

    def __init__(self) -> None:
        super().__init__("task_graph", TERMINAL_EVENTS)


# 全局单例：Redis Stream 支持多 worker 跨进程广播
task_graph_events = TaskGraphEventBus()
