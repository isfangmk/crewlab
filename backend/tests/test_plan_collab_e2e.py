"""端到端：任务列表与多智能体协作走真 HTTP / 真 LLM / 真 PG / 真 Redis。

前置：后端已用 scripts/service.ps1 启动，且配置了可用模型。
只造专属 tag 的会话，结束即删除；不 mock、不打桩执行缝。
"""

from __future__ import annotations

import asyncio
import json
import uuid

import httpx
import pytest

from tests.conftest import collect_turn_events, load_env, login_access_token

TAG = "e2e-plan-collab"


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
async def test_plan_frames_and_db() -> None:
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
        frames = await collect_turn_events(
            client,
            sid,
            {
                "content": (
                    "请用 update_plan 声明三步计划：第一步 key=a 标题『确认目标』；"
                    "第二步 key=b 标题『执行检查』；第三步 key=c 标题『汇总结论』。"
                    "然后用 mark_plan_item 把 a 标记为 done、结果为『已确认』，"
                    "把 b 标记为 running。完成后用一句话回复我计划已建立。"
                ),
                "thinking_enabled": False,
                "web_search_enabled": False,
                "attachment_ids": [],
            },
        )
        assert any(event == "done" for event, _ in frames), frames[-3:]
        assert not any(event == "error" for event, _ in frames), frames[-3:]

        plan_frames = [data for event, data in frames if event == "plan_updated"]
        assert plan_frames, "未收到 plan_updated 帧"
        last = plan_frames[-1]
        keys = [item["key"] for item in last["items"]]
        assert keys == ["a", "b", "c"], last

        # 权威 API：计划状态已落库，跨页面恢复靠它
        resp = await client.get(f"/api/v1/chat/sessions/{sid}/plan-items")
        resp.raise_for_status()
        items = resp.json()["items"]
        by_key = {item["key"]: item for item in items}
        assert by_key["a"]["status"] == "done"
        assert by_key["a"]["result"] == "已确认"
        assert by_key["b"]["status"] == "running"

        await client.delete(f"/api/v1/chat/sessions/{sid}")


@pytest.mark.asyncio
async def test_delegate_task_sub_sessions_and_recovery() -> None:
    env = load_env()
    base = f"http://{env.get('HOST', '127.0.0.1')}:{env.get('PORT', '18080')}"
    sid = ""
    child_ids: list[str] = []
    async with httpx.AsyncClient(base_url=base, timeout=300.0) as client:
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
        frames = await collect_turn_events(
            client,
            sid,
            {
                "content": (
                    "请用 delegate_task 派 2 个子代理："
                    "role=数字员 instruction=只做整数加法 mode=parallel task=计算 1+1，"
                    "role=文字员 instruction=只回答词义 mode=parallel task=说明『你好』的意思。"
                    "调用后等结果返回，再用一句话汇总。"
                ),
                "thinking_enabled": False,
                "web_search_enabled": False,
                "attachment_ids": [],
            },
        )
        assert any(event == "done" for event, _ in frames), frames[-3:]
        assert not any(event == "error" for event, _ in frames), frames[-3:]

        collab_frames = [data for event, data in frames if event == "collaboration_updated"]
        assert collab_frames, "未收到 collaboration_updated 帧"
        roles = {member["role"] for member in collab_frames[-1]["members"]}
        assert roles == {"数字员", "文字员"}, collab_frames[-1]

        # 权威 API：成员映射落库，含子 session_id
        resp = await client.get(f"/api/v1/chat/sessions/{sid}/collaboration-members")
        resp.raise_for_status()
        members = resp.json()["items"]
        assert len(members) == 2
        child_ids = [m["session_id"] for m in members]
        assert all(cid and cid != "pending" for cid in child_ids), members
        assert all(m["status"] == "done" for m in members), members

        # 子会话完整输出已落库（跨页面恢复的数据源）
        for cid in child_ids:
            msg_resp = await client.get(f"/api/v1/chat/sessions/{cid}/messages")
            msg_resp.raise_for_status()
            msgs = msg_resp.json()["items"]
            assert any(m["role"] == "user" for m in msgs), cid
            assert any(m["role"] == "assistant" and m.get("content") for m in msgs), cid

        await client.delete(f"/api/v1/chat/sessions/{sid}")
        for cid in child_ids:
            await client.delete(f"/api/v1/chat/sessions/{cid}")


@pytest.mark.asyncio
async def test_running_sub_session_attach_replays_frames() -> None:
    """新页面（第二个订阅者）能 attach 正在运行的子代理会话：拿到历史帧 + 后续增量。

    用 delegate_task 派一个会调用 run_python 慢一点的子代理；第二个客户端轮询子会话
    active-turn，拿到 turn_id 后从 0-0 订阅，验证能收到 user_message 与 done 终态。
    """
    env = load_env()
    base = f"http://{env.get('HOST', '127.0.0.1')}:{env.get('PORT', '18080')}"
    sid = ""
    child_ids: list[str] = []
    async with httpx.AsyncClient(base_url=base, timeout=300.0) as client:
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

        # 后台发起主回合（不在此等待），测试脚本扮演"新页面"。
        async def start_main() -> None:
            await collect_turn_events(
                client,
                sid,
                {
                    "content": (
                        "请用 delegate_task 派 1 个子代理：role=计算员 "
                        "instruction=必须调用 run_python 工具执行 print(sum(range(10000))) "
                        "task=计算 0 到 9999 的和。调用后等结果，再一句话汇总。"
                    ),
                    "thinking_enabled": False,
                    "web_search_enabled": False,
                    "attachment_ids": [],
                },
            )

        task = asyncio.create_task(start_main())

        # 轮询子会话出现：collaboration_members 落库后才有 session_id。
        child_session_id = ""
        for _ in range(120):
            resp = await client.get(f"/api/v1/chat/sessions/{sid}/collaboration-members")
            if resp.status_code == 200:
                members = resp.json()["items"]
                running = [m for m in members if m["session_id"] and m["session_id"] != "pending"]
                if running:
                    child_session_id = running[0]["session_id"]
                    child_ids.append(child_session_id)
                    break
            await asyncio.sleep(0.5)
        assert child_session_id, "子会话未创建"

        # 模拟新页面 attach：轮询 active-turn，再从 0-0 订阅同一子会话的帧流。
        turn_id = ""
        for _ in range(120):
            resp = await client.get(f"/api/v1/chat/sessions/{child_session_id}/active-turn")
            if resp.status_code == 200 and resp.json().get("turn_id"):
                turn_id = resp.json()["turn_id"]
                break
            await asyncio.sleep(0.25)
        assert turn_id, "子会话无活跃回合"

        seen: list[str] = []
        async with client.stream(
            "GET",
            f"/api/v1/chat/sessions/{child_session_id}/events",
            params={"turn_id": turn_id, "last_id": "0-0"},
        ) as events:
            events.raise_for_status()
            event_name = ""
            async for line in events.aiter_lines():
                if line.startswith("event:"):
                    event_name = line[6:].strip()
                    continue
                if line.startswith("data:") and line[5:].strip():
                    seen.append(event_name)
                    if event_name in ("done", "error"):
                        break

        assert "user_message" in seen, seen
        assert any(name in ("assistant_delta", "tool_start", "tool_end") for name in seen), seen
        assert "done" in seen and "error" not in seen, seen

        await task
        await client.delete(f"/api/v1/chat/sessions/{sid}")
        for cid in child_ids:
            await client.delete(f"/api/v1/chat/sessions/{cid}")
