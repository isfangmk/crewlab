"""沙盒 API 集成测试：列表、详情、概览。

覆盖范围：
  - 未登录访问被拒；
  - 列表按来源 / 状态筛选，且 total 与返回条数一致；
  - 详情能按 id 取回单条记录；
  - 概览统计与列表口径一致；
  - 非法筛选值返回 400，不是 500。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db import create_db_engine
from app.models.sandbox import SandboxExecution
from app.services.sandbox import sandbox_service
from tests.conftest import login_access_token


async def _seed_records(tag: str, count: int = 3) -> None:
    """插入本次用例专属的执行记录。

    source_ref 带唯一前缀，后续用 q=<前缀> 精确圈定本次数据；
    全局汇总/列表总数只断言 >=，不与历史数据较劲。
    """
    from app.config import get_settings

    engine = create_db_engine(get_settings().database_url)
    base = datetime.now(timezone.utc) - timedelta(minutes=10)
    try:
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as db:
            for i in range(count):
                db.add(
                    SandboxExecution(
                        id=f"exec-api-{tag}-{i}",
                        source=sandbox_service.SOURCE_WORKFLOW,
                        source_ref=f"api-{tag}-{i}",
                        session_id=f"sess-{tag}",
                        code=f"print({i})",
                        stdout=f"api-{tag}-{i}\n",
                        stderr="",
                        exit_code=0,
                        status=sandbox_service.STATUS_SUCCEEDED,
                        duration_ms=(i + 1) * 100,
                        network_enabled=False,
                        image="python:3.12-slim",
                        started_at=base + timedelta(minutes=i),
                    )
                )
            await db.commit()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_sandbox_api_requires_auth(api_base: str) -> None:
    """沙盒接口必须登录才能用。"""

    async with httpx.AsyncClient(base_url=api_base, timeout=30.0) as client:
        if (await client.get("/healthz")).status_code != 200:
            pytest.skip("后端未就绪")
        resp = await client.get("/api/v1/sandbox/executions")
        assert resp.status_code == 401, resp.text


@pytest.mark.asyncio
async def test_sandbox_list_detail_and_summary(env: dict[str, str], api_base: str) -> None:
    """列表、详情、概览三者口径要一致。"""

    tag = uuid.uuid4().hex[:10]
    await _seed_records(tag)
    query = f"api-{tag}"

    async with httpx.AsyncClient(base_url=api_base, timeout=60.0) as client:
        if (await client.get("/healthz")).status_code != 200:
            pytest.skip("后端未就绪")
        token = await login_access_token(client, env)
        headers = {"Authorization": f"Bearer {token}"}

        # 只查本次 tag 的数据，避开历史记录干扰。
        listed = await client.get(
            "/api/v1/sandbox/executions",
            params={"q": query, "limit": 200},
            headers=headers,
        )
        assert listed.status_code == 200, listed.text
        body = listed.json()
        items = body["items"]
        total = body["total"]
        assert isinstance(total, int)
        assert len(items) == 3, (len(items), body)
        assert len(items) == total
        for row in items:
            for key in ("code", "stdout", "duration_ms", "source", "status", "id"):
                assert key in row, row

        # 详情能按 id 取回本次记录，且字段与列表一致。
        first = items[0]
        detail = await client.get(
            f"/api/v1/sandbox/executions/{first['id']}", headers=headers
        )
        assert detail.status_code == 200, detail.text
        assert detail.json()["id"] == first["id"]
        assert detail.json()["source_ref"] == first["source_ref"]

        # 概览的 total 与全局列表口径一致；分组是字典、计数非负。
        all_listed = await client.get(
            "/api/v1/sandbox/executions", params={"limit": 1}, headers=headers
        )
        assert all_listed.status_code == 200, all_listed.text
        global_total = all_listed.json()["total"]
        summary = await client.get("/api/v1/sandbox/summary", headers=headers)
        assert summary.status_code == 200, summary.text
        stats = summary.json()
        assert stats["total"] == global_total
        assert isinstance(stats["by_source"], dict)
        assert isinstance(stats["by_status"], dict)
        assert stats["total"] >= 3
        assert isinstance(stats["avg_duration_ms"], int)

        # 按本次 tag 过滤后，耗时降序/升序都按数值单调排列。
        by_duration = await client.get(
            "/api/v1/sandbox/executions",
            params={"q": query, "sort_by": "duration_ms", "sort_order": "desc", "limit": 200},
            headers=headers,
        )
        assert by_duration.status_code == 200, by_duration.text
        durations = [row["duration_ms"] for row in by_duration.json()["items"]]
        assert durations == sorted(durations, reverse=True), durations

        by_duration_asc = await client.get(
            "/api/v1/sandbox/executions",
            params={"q": query, "sort_by": "duration_ms", "sort_order": "asc", "limit": 200},
            headers=headers,
        )
        assert by_duration_asc.status_code == 200, by_duration_asc.text
        durations_asc = [row["duration_ms"] for row in by_duration_asc.json()["items"]]
        assert durations_asc == sorted(durations_asc), durations_asc

        # 开始时间升序从最早开始。
        by_started = await client.get(
            "/api/v1/sandbox/executions",
            params={"q": query, "sort_by": "started_at", "sort_order": "asc", "limit": 200},
            headers=headers,
        )
        assert by_started.status_code == 200, by_started.text
        started = [row["started_at"] for row in by_started.json()["items"]]
        assert started == sorted(started), started

        bad_sort = await client.get(
            "/api/v1/sandbox/executions",
            params={"sort_by": "stdout"},
            headers=headers,
        )
        assert bad_sort.status_code == 400, bad_sort.text


@pytest.mark.asyncio
async def test_sandbox_list_rejects_unknown_filter(env: dict[str, str], api_base: str) -> None:
    """非法筛选值返回 400，不能是 500。"""

    async with httpx.AsyncClient(base_url=api_base, timeout=60.0) as client:
        if (await client.get("/healthz")).status_code != 200:
            pytest.skip("后端未就绪")
        token = await login_access_token(client, env)
        headers = {"Authorization": f"Bearer {token}"}

        resp = await client.get(
            "/api/v1/sandbox/executions", params={"source": "未知来源"}, headers=headers
        )
        assert resp.status_code == 400, resp.text


@pytest.mark.asyncio
async def test_sandbox_detail_404_for_unknown_id(env: dict[str, str], api_base: str) -> None:
    """查不存在的记录返回 404。"""

    async with httpx.AsyncClient(base_url=api_base, timeout=60.0) as client:
        if (await client.get("/healthz")).status_code != 200:
            pytest.skip("后端未就绪")
        token = await login_access_token(client, env)
        headers = {"Authorization": f"Bearer {token}"}

        resp = await client.get(
            "/api/v1/sandbox/executions/not-exist-id", headers=headers
        )
        assert resp.status_code == 404, resp.text
