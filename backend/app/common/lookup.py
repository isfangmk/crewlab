"""主键查询+缺失即报错的统一入口。

11 个服务各写一份 `db.get(Model, pk)` → 判空 → `raise LookupError`，
错误文案的中文标签是唯一差异，收口到此处由 label 传入。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import Select
from sqlalchemy.ext.asyncio import AsyncSession


async def get_or_raise(
    db: AsyncSession,
    model: type,
    pk: Any,
    *,
    label: str,
    stmt: Select | None = None,
) -> Any:
    """按主键（或自定义语句）取一行，取不到抛 LookupError（API 层映射 404）。"""

    row = await (db.scalar(stmt) if stmt is not None else db.get(model, pk))
    if row is None:
        raise LookupError(f"{label}不存在: {pk}")
    return row
