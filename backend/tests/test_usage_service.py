"""用量与成本聚合：手动单价、日界时区、软限额与缺价目口径。

固定测试租户下历史数据会累积：所有聚合断言都按本测试专属 channel 收口，
today_tokens 是全站口径只断言下界，设置写入用 upsert 避免重复键。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.models.llm import AppSetting, LlmProvider
from app.models.observation import ObservationTurn
from app.services.observability.usage_service import parse_model_prices, usage_summary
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


def _provider(provider_id: str, models: str, prices: dict | None) -> LlmProvider:
    return LlmProvider(
        provider_id=provider_id,
        label=provider_id,
        base_url="http://example.invalid",
        api_key="k",
        models=models,
        default_model=models.split(",")[0],
        enabled=True,
        model_prices_json=json.dumps(prices) if prices is not None else None,
    )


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


def test_parse_model_prices_contract() -> None:
    """合法条目归一为 (输入, 输出)；缺侧按 0；非法结构显式失败。"""

    assert parse_model_prices(None) == {}
    assert parse_model_prices("") == {}
    parsed = parse_model_prices('{"m": {"input_per_1m": 3.5}}')
    assert parsed == {"m": (3.5, 0.0)}
    parsed = parse_model_prices('{"m": {"input_per_1m": 3, "output_per_1m": 7}}')
    assert parsed == {"m": (3.0, 7.0)}

    with pytest.raises(ValueError):
        parse_model_prices("{bad json")
    with pytest.raises(ValueError):
        parse_model_prices("[]")
    with pytest.raises(ValueError):
        parse_model_prices('{"m": {"input_per_1m": -1}}')
    with pytest.raises(ValueError):
        parse_model_prices('{"m": {}}')
    with pytest.raises(ValueError):
        parse_model_prices('{"m": {"input_per_1m": "x"}}')


@pytest.mark.asyncio
async def test_usage_summary_costs_and_unpriced() -> None:
    """价目模型计成本；缺价目模型 cost=None 并计未计价回合，不按 0 计。"""

    async def body(db) -> None:
        await _seed_settings(db)
        tag = uuid.uuid4().hex[:8]
        model_a, model_b = f"model-a-{tag}", f"model-b-{tag}"
        agent_x, agent_y = f"agent-x-{tag}", f"agent-y-{tag}"
        channel = f"usage-cost-{tag}"
        # model-a 有价（输入 3.5 / 输出 7 每 1M）；model-b 无价目
        db.add(
            _provider(
                f"p1-{tag}",
                f"{model_a},{model_b}",
                {model_a: {"input_per_1m": 3.5, "output_per_1m": 7.0}},
            )
        )
        t0 = datetime(2026, 11, 10, 2, 0, tzinfo=timezone.utc)
        db.add(_turn(model_a, agent_x, channel, t0, 1_000_000, 500_000))
        db.add(_turn(model_a, agent_x, channel, t0, 2_000_000, 500_000))
        db.add(_turn(model_b, agent_y, channel, t0, 1_000_000, 1_000_000))
        await db.commit()

        result = await usage_summary(db, channel=channel)
        stats = result["stats"]
        # 总计行不带分组键（API 出参 schema 禁止多余字段）
        assert "key" not in stats
        assert stats["turns"] == 3
        assert stats["prompt_tokens"] == 4_000_000
        assert stats["completion_tokens"] == 2_000_000
        assert stats["total_tokens"] == 6_000_000
        # 只有 model-b 的 1 个回合未计价：总成本半真不给，记 None
        assert stats["cost"] is None
        assert stats["unpriced_turns"] == 1
        assert stats["unpriced_tokens"] == 2_000_000

        by_model = {row["key"]: row for row in result["by_model"]}
        # model-a: 3.5*3 + 7*1 = 17.5（每 1M 单价 × 百万数）
        assert by_model[model_a]["cost"] == pytest.approx(17.5)
        assert by_model[model_a]["unpriced_turns"] == 0
        assert by_model[model_b]["cost"] is None
        assert by_model[model_b]["unpriced_turns"] == 1
        # 按总 token 降序：model-a 5M 在前
        assert [r["key"] for r in result["by_model"]] == [model_a, model_b]

        by_agent = {row["key"]: row for row in result["by_agent"]}
        assert by_agent[agent_x]["cost"] == pytest.approx(17.5)
        assert by_agent[agent_y]["cost"] is None

        # 按日聚合跨模型混价：当天含未计价回合 → cost=None
        assert len(result["by_day"]) == 1
        assert result["by_day"][0]["cost"] is None
        assert result["by_day"][0]["total_tokens"] == 6_000_000
        assert result["facets"]["models"] == [model_a, model_b]
        assert result["facets"]["agents"] == [agent_x, agent_y]

    await with_isolated_tenant(body)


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
