"""ADK 事件的 token 用量读取。

headless 回合与浏览器流式回合各曾写一份，逐字相同；用法一致（禁止假 0），
收口于此，两个调用方只保留一个带下划线的本地别名。
"""

from __future__ import annotations

from typing import Any


def usage_from_event(event: Any) -> tuple[int | None, int | None, int | None] | None:
    """读本事件 usage；无有效 token 字段则返回 None（禁止假 0）。"""

    meta = getattr(event, "usage_metadata", None)
    if meta is None:
        return None
    prompt = getattr(meta, "prompt_token_count", None)
    completion = getattr(meta, "candidates_token_count", None)
    total = getattr(meta, "total_token_count", None)
    if not isinstance(prompt, int) and not isinstance(completion, int) and not isinstance(total, int):
        return None
    return (
        prompt if isinstance(prompt, int) else None,
        completion if isinstance(completion, int) else None,
        total if isinstance(total, int) else None,
    )
