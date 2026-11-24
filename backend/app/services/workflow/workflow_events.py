"""工作流运行的事件总线。

一次运行只跑一次，事件要能被多个订阅者接续看到：发起方与查看方各连各的流，
任一方断开都不影响运行本身。缓冲区负责补发：订阅方连上来时先推已发生事件，
再挂队列接收后续事件，直到 run_finished 才关闭通道、回收缓冲。

底层 Redis Stream 跨进程广播，公开接口由通用 EventBus 提供；本模块只声明领域参数。
"""

from __future__ import annotations

from app.services.eventbus.redis_stream import EventBus

# 只有真正结束的运行才关闭通道；等待人工的运行还要继续推续跑事件
TERMINAL_EVENTS = ("run_finished",)

# 全局单例：Redis Stream 支持多 worker 跨进程广播
workflow_events = EventBus("workflow", TERMINAL_EVENTS)
