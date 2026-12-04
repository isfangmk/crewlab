"""用量统计：observation_turns 按日/模型/助理汇总。

数据源是 observation_turns（逐回合、带模型/助理/时间索引列），
chat_messages.stats_json 只用于气泡展示，不进聚合。
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.llm import AppSetting
from app.models.observation import ObservationTurn
from app.services.platform.app_settings_service import get_system_timezone

logger = logging.getLogger(__name__)


def _day_expr(offset_minutes: int):
    """按配置时区的固定偏移切日界。"""

    return func.to_char(
        ObservationTurn.started_at + text(f"interval '{offset_minutes} minutes'"),
        "YYYY-MM-DD",
    )


class _Acc:
    """一个分组的累计量；duration 用 sum/count 再平均，避免组间平均再平均。"""

    __slots__ = (
        "turns",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "duration_sum",
        "duration_n",
    )

    def __init__(self) -> None:
        self.turns = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.total_tokens = 0
        self.duration_sum = 0
        self.duration_n = 0

    def add(
        self,
        *,
        turns: int,
        prompt: int,
        completion: int,
        total: int,
        duration_sum: int | None,
        duration_n: int,
    ) -> None:
        self.turns += turns
        self.prompt_tokens += prompt
        self.completion_tokens += completion
        self.total_tokens += total
        self.duration_sum += duration_sum or 0
        self.duration_n += duration_n

    def row(self, key: str) -> dict:
        return {
            "key": key,
            "turns": self.turns,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "duration_avg_ms": (self.duration_sum / self.duration_n) if self.duration_n else None,
        }


async def usage_summary(
    db: AsyncSession,
    *,
    started_from: datetime | None = None,
    started_to: datetime | None = None,
    agent_id: str | None = None,
    model: str | None = None,
    channel: str | None = None,
) -> dict:
    """按 日×模型×助理×渠道 一次分组取数，Python 侧滚动三视角。"""

    if started_from is not None and started_to is not None and started_from > started_to:
        raise ValueError("started_from 不能晚于 started_to")

    _, tz = await get_system_timezone(db)
    offset_minutes = int((tz.utcoffset(None) or timedelta()).total_seconds() // 60)
    day_expr = _day_expr(offset_minutes)
    day = day_expr.label("day")

    filters = []
    if started_from is not None:
        filters.append(ObservationTurn.started_at >= started_from)
    if started_to is not None:
        filters.append(ObservationTurn.started_at <= started_to)
    if agent_id is not None:
        filters.append(ObservationTurn.agent_id == agent_id)
    if model is not None:
        filters.append(ObservationTurn.model == model)
    if channel is not None:
        filters.append(ObservationTurn.channel == channel)

    stmt = (
        select(
            day,
            ObservationTurn.model,
            ObservationTurn.agent_id,
            ObservationTurn.channel,
            func.count().label("turns"),
            func.coalesce(func.sum(ObservationTurn.prompt_tokens), 0),
            func.coalesce(func.sum(ObservationTurn.completion_tokens), 0),
            func.coalesce(func.sum(ObservationTurn.total_tokens), 0),
            func.sum(ObservationTurn.duration_ms),
            func.count(ObservationTurn.duration_ms),
        )
        .where(*filters)
        .group_by(day, ObservationTurn.model, ObservationTurn.agent_id, ObservationTurn.channel)
    )
    rows = (await db.execute(stmt)).all()

    by_day: dict[str, _Acc] = {}
    by_model: dict[str, _Acc] = {}
    by_agent: dict[str, _Acc] = {}
    total = _Acc()
    models_seen: set[str] = set()
    agents_seen: set[str] = set()
    channels_seen: set[str] = set()
    for row in rows:
        day_key, model_key, agent_key, channel_key = row[0], row[1], row[2], row[3]
        models_seen.add(model_key)
        agents_seen.add(agent_key)
        channels_seen.add(channel_key)
        turns = row[4]
        prompt = int(row[5] or 0)
        completion = int(row[6] or 0)
        total_tokens = int(row[7] or 0)
        duration_sum, duration_n = row[8], row[9]
        for bucket, key in ((by_day, day_key), (by_model, model_key), (by_agent, agent_key)):
            bucket.setdefault(key, _Acc()).add(
                turns=turns,
                prompt=prompt,
                completion=completion,
                total=total_tokens,
                duration_sum=duration_sum,
                duration_n=duration_n,
            )
        total.add(
            turns=turns,
            prompt=prompt,
            completion=completion,
            total=total_tokens,
            duration_sum=duration_sum,
            duration_n=duration_n,
        )

    stats = total.row("stats")
    stats.pop("key", None)

    soft_limit_raw = await db.scalar(select(AppSetting).where(AppSetting.key == "usage.daily_token_soft_limit"))
    soft_limit = (
        int(soft_limit_raw.value)
        if soft_limit_raw is not None and soft_limit_raw.value != ""
        else None
    )
    today_stmt = select(func.coalesce(func.sum(ObservationTurn.total_tokens), 0)).where(
        day_expr == datetime.now(tz).strftime("%Y-%m-%d")
    )
    today_tokens = int((await db.execute(today_stmt)).scalar_one() or 0)

    return {
        "stats": stats,
        "by_day": [by_day[k].row(k) for k in sorted(by_day)],
        "by_model": [
            by_model[k].row(k)
            for k in sorted(by_model, key=lambda k: (-by_model[k].total_tokens, k))
        ],
        "by_agent": [
            by_agent[k].row(k)
            for k in sorted(by_agent, key=lambda k: (-by_agent[k].total_tokens, k))
        ],
        "facets": {
            "models": sorted(models_seen),
            "agents": sorted(agents_seen),
            "channels": sorted(channels_seen),
        },
        "soft_limit_tokens": soft_limit,
        "today_tokens": today_tokens,
    }
