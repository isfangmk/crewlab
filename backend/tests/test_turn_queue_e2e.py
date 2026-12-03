"""端到端：队列 FIFO / 插话优先 / 后端权威 busy 判定。

前置：后端已用 scripts/service.ps1 启动，且配置了可用模型。
"""

from __future__ import annotations

import asyncio
import time
import uuid

import httpx
import pytest

from tests.conftest import collect_turn_events, load_env, login_access_token

TAG = "e2e-turn-queue"


def _pick_model(catalog: dict) -> tuple[str, str]:
    default = catalog.get("default") or {}
    provider, model = default.get("provider"), default.get("model")
    if provider and model:
        return provider, model
    for p in catalog.get("providers", []):
        if p.get("models"):
            return p["id"], p["models"][0]
    raise LookupError("无可用模型")


async def _new_session(client: httpx.AsyncClient, provider: str, model: str) -> str:
    resp = await client.post(
        "/api/v1/chat/sessions",
        json={
            "title": f"{TAG}-{uuid.uuid4().hex[:6]}",
            "provider": provider,
            "model": model,
            "agent_id": "default",
        },
    )
    resp.raise_for_status()
    return resp.json()["id"]


@pytest.mark.asyncio
async def test_queue_fifo_interject_and_busy() -> None:
    """回答中入队→依次消费；插话优先；busy 由后端回合登记权威判定。"""
    env = load_env()
    base = f"http://{env.get('HOST', '127.0.0.1')}:{env.get('PORT', '18080')}"
    # client 必须覆盖整个回合链路：在 with 外使用会撞 "client has been closed"。
    async with httpx.AsyncClient(base_url=base, timeout=240.0) as client:
        if (await client.get("/healthz")).status_code != 200:
            pytest.skip("后端未就绪")
        token = await login_access_token(client, env)
        client.headers["Authorization"] = f"Bearer {token}"
        catalog_resp = await client.get("/api/v1/aiops/models")
        if catalog_resp.status_code != 200:
            pytest.skip("无模型目录")
        try:
            provider, model = _pick_model(catalog_resp.json())
        except LookupError as exc:
            pytest.skip(str(exc))

        sid = await _new_session(client, provider, model)
        # 先发一条慢问题占住回合（让模型做一件耗时的事，保证入队时 busy）。
        task = asyncio.create_task(
            collect_turn_events(
                client,
                sid,
                {
                    "content": "请详细列举太阳系的八大行星，逐一说明每颗行星的特点，越详细越好。",
                    "thinking_enabled": False,
                    "web_search_enabled": False,
                    "attachment_ids": [],
                },
            )
        )
        try:
            # 等回合登记为 running（后端权威 busy）
            deadline = time.monotonic() + 10
            busy = False
            while time.monotonic() < deadline:
                active = (await client.get(f"/api/v1/chat/sessions/{sid}/active-turn")).json()
                if active.get("turn_id"):
                    busy = True
                    break
                await asyncio.sleep(0.2)
            assert busy, "首个回合未进入 running，无法验证 busy 判定"

            # 回答中入队两条
            r1 = await client.post(
                f"/api/v1/chat/sessions/{sid}/queue",
                json={"content": "排队问题一：1+1=?"},
            )
            r1.raise_for_status()
            assert r1.json()["busy"] is True, "后端应权威判定为 busy"
            item1 = r1.json()["item_id"]

            r2 = await client.post(
                f"/api/v1/chat/sessions/{sid}/queue",
                json={"content": "排队问题二：2+2=?"},
            )
            r2.raise_for_status()
            item2 = r2.json()["item_id"]

            listed = (await client.get(f"/api/v1/chat/sessions/{sid}/queue")).json()
            assert [it["item_id"] for it in listed["items"]] == [item1, item2]
            # 改正文：只动 content
            u = await client.patch(
                f"/api/v1/chat/sessions/{sid}/queue/{item1}",
                json={"content": "排队问题一（已改）：3+3=?"},
            )
            u.raise_for_status()
            listed = (await client.get(f"/api/v1/chat/sessions/{sid}/queue")).json()
            assert listed["items"][0]["content"] == "排队问题一（已改）：3+3=?"
            # 插话第二条：标记优先 + 打断当前回合
            ij = await client.post(
                f"/api/v1/chat/sessions/{sid}/queue/{item2}/interject"
            )
            ij.raise_for_status()
            listed = (await client.get(f"/api/v1/chat/sessions/{sid}/queue")).json()
            assert listed["items"][1]["interrupt"] is True

            # 等首个回合结束，队列链式消费完成
            first_frames = await task
            assert any(e == "done" for e, _ in first_frames)

            # 首回合可能以 interrupted 收尾；等队列排空（最多 180s）
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                active = (await client.get(f"/api/v1/chat/sessions/{sid}/active-turn")).json()
                total = (await client.get(f"/api/v1/chat/sessions/{sid}/queue")).json()["total"]
                if not active.get("turn_id") and total == 0:
                    break
                await asyncio.sleep(1)
            else:
                pytest.fail("队列未被消费完")

            # 落库消息里应包含插话项（优先）与改正文后的排队项，顺序：插话在前
            msgs = (await client.get(f"/api/v1/chat/sessions/{sid}/messages")).json()["items"]
            contents = [m["content"] for m in msgs if m.get("role") == "user"]
            assert any("2+2" in c for c in contents), "插话内容未执行"
            assert any("3+3" in c for c in contents), "改正文后的排队内容未执行"
            assert contents.index("排队问题二：2+2=?") < contents.index("排队问题一（已改）：3+3=?")
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
