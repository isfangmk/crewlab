"""默认模型选择：default_provider 缺失/失效时回退到首个启用 provider。

修复根因：删除/禁用默认供应商会清掉 default_provider 设置项，但库里仍有其它
启用的 provider；此前 get_default_selection 抛错让整个模型目录返回 409，前端
显示「缺少 default_provider 设置」。这里验证回退口径。用真 PG 的独立测试租户，
不碰真实数据。
"""

from __future__ import annotations

import uuid

import pytest

from app.models.llm import AppSetting, LlmProvider
from app.services.platform.llm_config import get_default_selection
from tests.conftest import with_isolated_tenant


def _provider(provider_id: str, enabled: bool) -> LlmProvider:
    return LlmProvider(
        provider_id=provider_id,
        label=provider_id,
        base_url="http://example.invalid",
        api_key="k",
        models="m1,m2",
        default_model="m1",
        enabled=enabled,
    )


@pytest.mark.asyncio
async def test_fallback_when_default_setting_missing() -> None:
    """default_provider 设置项缺失：回退到首个启用的 provider，不抛错。"""

    async def body(db) -> None:
        db.add(_provider(f"first-{uuid.uuid4().hex[:8]}", enabled=True))
        await db.commit()
        assert (await get_default_selection(db))[1] == "m1"

    await with_isolated_tenant(body)


@pytest.mark.asyncio
async def test_fallback_when_default_points_to_disabled() -> None:
    """default_provider 指向已禁用 provider：回退到首个启用 provider。"""

    async def body(db) -> None:
        dead = f"deleted-{uuid.uuid4().hex[:8]}"
        alive = f"alive-{uuid.uuid4().hex[:8]}"
        db.add(_provider(dead, enabled=False))
        db.add(_provider(alive, enabled=True))
        db.add(AppSetting(key="default_provider", value=dead))
        await db.commit()
        assert await get_default_selection(db) == (alive, "m1")

    await with_isolated_tenant(body)


@pytest.mark.asyncio
async def test_uses_valid_default_setting() -> None:
    """default_provider 指向启用的 provider：按偏好返回，不回退。"""

    async def body(db) -> None:
        a = f"a-{uuid.uuid4().hex[:8]}"
        b = f"b-{uuid.uuid4().hex[:8]}"
        db.add(_provider(a, enabled=True))
        db.add(_provider(b, enabled=True))
        db.add(AppSetting(key="default_provider", value=b))
        await db.commit()
        assert await get_default_selection(db) == (b, "m1")

    await with_isolated_tenant(body)


@pytest.mark.asyncio
async def test_no_enabled_provider_still_fails() -> None:
    """没有任何启用 provider 时仍显式失败（无模型可选）。"""

    async def body(db) -> None:
        db.add(_provider(f"off-{uuid.uuid4().hex[:8]}", enabled=False))
        await db.commit()
        with pytest.raises(LookupError, match="配置-模型为空"):
            await get_default_selection(db)

    await with_isolated_tenant(body)
