"""默认模型选择：default_provider 缺失/失效时回退到首个启用 provider。

修复根因：删除/禁用默认供应商会清掉 default_provider 设置项，但库里仍有其它
启用的 provider；此前 get_default_selection 抛错让整个模型目录返回 409，前端
显示「缺少 default_provider 设置」。这里验证回退口径。

固定测试租户里已有 seed provider / default_provider 设置，且历史数据会累积。
每个用例在自己的事务里改写这些共享行、断言后回滚，精确控制「唯一的启用
provider」与「设置项指向谁」，不依赖全局状态，也不污染其它测试。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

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


async def _only_my_providers(db, *providers: LlmProvider) -> None:
    """禁用所有现存 provider，只留本用例新建的：回退目标唯一且确定。"""
    for row in (await db.scalars(select(LlmProvider).where(LlmProvider.enabled.is_(True)))).all():
        row.enabled = False
    for item in providers:
        db.add(item)
    await db.flush()


async def _set_default_provider(db, value: str | None) -> None:
    """把 default_provider 设置改成指定值；None 表示删掉设置项。"""
    row = await db.scalar(select(AppSetting).where(AppSetting.key == "default_provider"))
    if value is None:
        if row is not None:
            await db.delete(row)
    elif row is None:
        db.add(AppSetting(key="default_provider", value=value))
    else:
        row.value = value
    await db.flush()


@pytest.mark.asyncio
async def test_fallback_when_default_setting_missing() -> None:
    """default_provider 设置项缺失：回退到首个启用的 provider，不抛错。"""

    async def body(db) -> None:
        mine = _provider(f"first-{uuid.uuid4().hex[:8]}", enabled=True)
        await _only_my_providers(db, mine)
        await _set_default_provider(db, None)
        assert await get_default_selection(db) == (mine.provider_id, "m1")
        await db.rollback()

    await with_isolated_tenant(body)


@pytest.mark.asyncio
async def test_fallback_when_default_points_to_disabled() -> None:
    """default_provider 指向已禁用 provider：回退到首个启用 provider。"""

    async def body(db) -> None:
        dead = _provider(f"deleted-{uuid.uuid4().hex[:8]}", enabled=False)
        alive = _provider(f"alive-{uuid.uuid4().hex[:8]}", enabled=True)
        await _only_my_providers(db, dead, alive)
        await _set_default_provider(db, dead.provider_id)
        assert await get_default_selection(db) == (alive.provider_id, "m1")
        await db.rollback()

    await with_isolated_tenant(body)


@pytest.mark.asyncio
async def test_uses_valid_default_setting() -> None:
    """default_provider 指向启用的 provider：按偏好返回，不回退。"""

    async def body(db) -> None:
        a = _provider(f"a-{uuid.uuid4().hex[:8]}", enabled=True)
        b = _provider(f"b-{uuid.uuid4().hex[:8]}", enabled=True)
        await _only_my_providers(db, a, b)
        await _set_default_provider(db, b.provider_id)
        assert await get_default_selection(db) == (b.provider_id, "m1")
        await db.rollback()

    await with_isolated_tenant(body)


@pytest.mark.asyncio
async def test_no_enabled_provider_still_fails() -> None:
    """没有任何启用 provider 时仍显式失败（无模型可选）。"""

    async def body(db) -> None:
        await _only_my_providers(db, _provider(f"off-{uuid.uuid4().hex[:8]}", enabled=False))
        with pytest.raises(LookupError, match="配置-模型为空"):
            await get_default_selection(db)
        await db.rollback()

    await with_isolated_tenant(body)
