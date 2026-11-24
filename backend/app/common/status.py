"""跨领域共享的轻量状态常量：避免各处硬编码同一取值。"""

from __future__ import annotations

# 任务图节点终态：调度与执行两处必须同一口径，否则节点状态判断漂移。
TERMINAL_NODE = ("succeeded", "failed", "skipped", "stopped")

# 运行实例的运行中状态：workflow / eval / observation 共用。
RUN_RUNNING = "running"
