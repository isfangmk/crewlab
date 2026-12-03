"""插话后 ADK 上下文不丢：被打断的问答对模型仍可见。

回归测试：旧实现插话时 rewind 撤销 ADK 事件，DB 却已落库半句，两轨不一致，
模型后续看不到被中断的问答（"接着第一个任务"答"看不到"）。
本测试用 HTTP + LLM 复现该场景，断言修复后模型能正确回答。
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid

import httpx
import pytest

from tests.conftest import collect_turn_events, load_env, login_access_token

TAG = "e2e-interject-context"


def _pick_model(catalog: dict) -> tuple[str, str]:
    default = catalog.get("default") or {}
    provider, model = default.get("provider"), default.get("model")
    if provider and model:
        return provider, model
    for p in catalog.get("providers", []):
        if p.get("models"):
            return p["id"], p["models"][0]
    raise LookupError("无可用模型")


async def _collect_turn_by_id(
    client: httpx.AsyncClient, session_id: str, turn_id: str
) -> list[tuple[str, dict]]:
    """按已登记的 turn_id 订阅帧流，等 done 返回（Redis Stream 回放保证不丢帧）。"""

    frames: list[tuple[str, dict]] = []
    async with client.stream(
        "GET",
        f"/api/v1/chat/sessions/{session_id}/events",
        params={"turn_id": turn_id},
    ) as events:
        events.raise_for_status()
        event_name = ""
        async for line in events.aiter_lines():
            if line.startswith("event:"):
                event_name = line[6:].strip()
                continue
            if not line.startswith("data:") or line[5:].strip() == "":
                continue
            data = json.loads(line[5:].strip())
            frames.append((event_name, data))
            if event_name == "done":
                break
    return frames


async def _wait_interject_turn(
    client: httpx.AsyncClient, session_id: str, timeout_s: float = 30
) -> str:
    """订阅全局通知，抓插话后新回合的 turn_id（比轮询 active-turn 精确，不吃竞态）。"""

    # last_id=0-0 从头回放：用 session_id 精确锁定本测试会话的两条
    # turn_started（首回合、插话回合），历史通知属于别的会话不会命中。
    async with client.stream("GET", "/api/v1/events", params={"last_id": "0-0"}) as events:
        events.raise_for_status()
        deadline = time.monotonic() + timeout_s
        event_name = ""
        seen = 0
        async for line in events.aiter_lines():
            if time.monotonic() > deadline:
                break
            if line.startswith("event:"):
                event_name = line[6:].strip()
                continue
            if not line.startswith("data:") or line[5:].strip() == "":
                continue
            data = json.loads(line[5:].strip())
            if event_name == "turn_started" and data.get("session_id") == session_id:
                seen += 1
                # 回放里第一个是本会话首回合；插话后的新回合是第二个
                if seen >= 2:
                    return data.get("turn_id", "")
    return ""


async def _new_session(client: httpx.AsyncClient, provider: str, model: str) -> str:
    resp = await client.post(
        "/api/v1/chat/sessions",
        json={"title": f"{TAG}-{uuid.uuid4().hex[:6]}", "provider": provider, "model": model, "agent_id": "default"},
    )
    resp.raise_for_status()
    return resp.json()["id"]


@pytest.mark.asyncio
async def test_interject_keeps_context() -> None:
    env = load_env()
    base = f"http://{env.get('HOST', '127.0.0.1')}:{env.get('PORT', '18080')}"
    sid = ""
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
        # 后台任务在断言失败时也要收掉，否则 stream 连接悬挂、client 无法关闭。
        bg_tasks: list[asyncio.Task] = []
        try:
            # 长问题占住回合
            first = asyncio.create_task(
                collect_turn_events(
                    client, sid,
                    {"content": "请详细列举太阳系的八大行星，并逐一说明每颗行星的轨道周期、直径和主要特征，越详细越好。", "thinking_enabled": False, "web_search_enabled": False, "attachment_ids": []},
                )
            )
            bg_tasks.append(first)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if (await client.get(f"/api/v1/chat/sessions/{sid}/active-turn")).json().get("turn_id"):
                    break
                await asyncio.sleep(0.2)
            else:
                pytest.fail("首个回合未进入 running")

            # 入队 + 插话打断（先挂通知订阅，避免错过 turn_started）
            wait_task = asyncio.create_task(_wait_interject_turn(client, sid))
            bg_tasks.append(wait_task)
            r = await client.post(
                f"/api/v1/chat/sessions/{sid}/queue",
                json={"content": "记住数字 42"},
            )
            r.raise_for_status()
            item_id = r.json()["item_id"]
            ij = await client.post(f"/api/v1/chat/sessions/{sid}/queue/{item_id}/interject")
            ij.raise_for_status()

            # 先等被中断回合收尾，再从通知里取插话回合的 turn_id
            await first
            interject_turn_id = await wait_task
            if not interject_turn_id:
                pytest.fail("插话回合未进入 running")

            # 订阅插话回合事件
            collect_task = asyncio.create_task(
                _collect_turn_by_id(client, sid, interject_turn_id)
            )
            bg_tasks.append(collect_task)

            # 等插话回合完成
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                active = (await client.get(f"/api/v1/chat/sessions/{sid}/active-turn")).json()
                total = (await client.get(f"/api/v1/chat/sessions/{sid}/queue")).json()["total"]
                if not active.get("turn_id") and total == 0:
                    break
                await asyncio.sleep(1)
            else:
                pytest.fail("插话回合未完成")

            interject_frames = await collect_task
            interject_answer = "".join(
                data.get("delta", "")
                for event, data in interject_frames
                if event == "assistant_delta"
            )
            print(f"\n插话回合回答: {interject_answer[:200]}")
            # 回归点：旧实现把被中断的半句只落 DB，ADK 历史里本轮没有 assistant，
            # 模型把插话当成对上一题的补充，继续答太阳系。修复后半句补进 ADK，
            # 插话回合必须回应插话内容本身。
            assert "42" in interject_answer, (
                f"插话回合串答到上一题，回答={interject_answer[:200]}"
            )

            # 追问：模型应能看到被中断的"太阳系八大行星"问题
            frames = await collect_turn_events(
                client, sid,
                {"content": "我第一个问题问的是什么？只回答主题，简短回答。", "thinking_enabled": False, "web_search_enabled": False, "attachment_ids": []},
            )
            answer = "".join(
                data.get("delta", "")
                for event, data in frames
                if event == "assistant_delta"
            )
            print(f"\n模型回答: {answer[:200]}")
            assert "太阳系" in answer or "行星" in answer, (
                f"模型看不到被中断的问答，回答={answer[:200]}"
            )
        finally:
            for task in bg_tasks:
                if not task.done():
                    task.cancel()
            for task in bg_tasks:
                try:
                    await task
                except asyncio.CancelledError:
                    pass
