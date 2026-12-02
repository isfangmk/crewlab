"""跨领域共享的轻量状态常量：避免各处硬编码同一取值。"""

from __future__ import annotations

# 运行实例的运行中状态：workflow / eval / observation 共用。
RUN_RUNNING = "running"
