"""后台任务登记：create_task 后持有强引用防 GC，结束即移除。

三处（对话流编排 / 任务图 / 工作流运行）此前各写一份同构实现，统一在此。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from typing import Any

_tasks: set[asyncio.Task[Any]] = set()


def spawn_tracked(awaitable: Awaitable[Any]) -> asyncio.Task[Any]:
    """登记后台 awaitable，返回 task；调用方无需再自己维护强引用集合。"""

    task = asyncio.create_task(awaitable)  # type: ignore[arg-type]
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task
