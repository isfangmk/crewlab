"""用量聚合：日界时区与软限额口径。

固定测试租户下历史数据会累积：所有聚合断言都按本测试专属 channel 收口，
today_tokens 是全站口径只断言下界，设置写入用 upsert 避免重复键。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.models.llm import AppSetting
from app.models.observation import ObservationTurn
from app.services.observability.usage_service import usage_summary
from tests.conftest import with_isolated_tenant


async def _put_setting(db, key: str, value: str) -> None:
    """upsert：固定租户反复跑不会撞 (tenant_id, key) 唯一约束。"""
    row = await db.scalar(select(AppSetting).where(AppSetting.key == key))
    if row is None:
        db.add(AppSetting(key=key, value=value))
    else:
        row.value = value
    await db.commit()


async def _seed_settings(db) -> None:
    await _put_setting(db, "observability.timezone", "UTC+08:00")


def _turn(
    model: str, agent: str, channel: str, started_at: datetime, prompt: int, completion: int
) -> ObservationTurn:
    return ObservationTurn(
        id=f"t_{uuid.uuid4().hex[:10]}",
        session_id=f"s-{uuid.uuid4().hex[:10]}",
        agent_id=agent,
        provider="p",
        model=model,
        channel=channel,
        status="ok",
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=prompt + completion,
        duration_ms=1000,
        started_at=started_at,
    )


@pytest.mark.asyncio
async def test_usage_summary_day_bucket_uses_configured_timezone() -> None:
    """日界按配置时区（UTC+8）切：17:30Z 落到次日，而不是 UTC 当天。"""

    async def body(db) -> None:
        await _seed_settings(db)
        tag = uuid.uuid4().hex[:8]
        # 2026-11-14 17:30Z = 2026-11-15 01:30 (+8)
        db.add(
            _turn(
                f"model-{tag}",
                f"agent-{tag}",
                f"usage-tz-{tag}",
                datetime(2026, 11, 14, 17, 30, tzinfo=timezone.utc),
                10,
                10,
            )
        )
        await db.commit()

        result = await usage_summary(db, agent_id=f"agent-{tag}")
        assert [row["key"] for row in result["by_day"]] == ["2026-11-15"]

    await with_isolated_tenant(body)


@pytest.mark.asyncio
async def test_usage_summary_soft_limit_and_filters() -> None:
    """软限额只提醒（读数透出）；时间/模型过滤生效；起点晚于终点显式报错。"""

    async def body(db) -> None:
        await _seed_settings(db)
        await _put_setting(db, "usage.daily_token_soft_limit", "50")
        tag = uuid.uuid4().hex[:8]
        model_a, model_b = f"model-a-{tag}", f"model-b-{tag}"
        agent, channel = f"agent-{tag}", f"usage-limit-{tag}"
        # 写入口径是 UTC 墙钟（见 models/base.AwareDateTime 注释）；同一时刻在 +8 的日界由聚合侧切
        now = datetime.now(timezone.utc)
        db.add(_turn(model_a, agent, channel, now, 30, 20))
        db.add(_turn(model_b, agent, channel, datetime(2026, 11, 1, 2, 0, tzinfo=timezone.utc), 999, 999))
        await db.commit()

        result = await usage_summary(db, channel=channel)
        assert result["soft_limit_tokens"] == 50
        # today_tokens 是全站口径、不跟随筛选，历史累积下只断言下界
        assert result["today_tokens"] >= 50

        only_model_b = await usage_summary(db, channel=channel, model=model_b)
        assert only_model_b["stats"]["turns"] == 1
        # 今日用量不跟随筛选：软限额看的是全站今天
        assert only_model_b["today_tokens"] >= 50

        ranged = await usage_summary(
            db,
            channel=channel,
            started_from=datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc),
            started_to=datetime(2026, 11, 2, 0, 0, tzinfo=timezone.utc),
        )
        assert ranged["stats"]["turns"] == 1
        assert ranged["stats"]["prompt_tokens"] == 999

        with pytest.raises(ValueError):
            await usage_summary(
                db,
                started_from=datetime(2026, 2, 1, tzinfo=timezone.utc),
                started_to=datetime(2026, 1, 1, tzinfo=timezone.utc),
            )

    await with_isolated_tenant(body)
