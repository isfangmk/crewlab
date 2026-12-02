"""端到端：四个横切插件接进真实 Runner 后，计费/耗时/首字时延与工具治理全链路。

前置：后端已用 scripts/service.ps1 启动（含 sandbox），且配置了可用模型。
全部用真实依赖（真 HTTP、真 LLM、真 PG、真沙盒），只造专属 tag 的会话/助理，结束即清理。
不 mock、不打桩执行缝。
"""

from __future__ import annotations

import json
import uuid

import httpx
import pytest

from tests.conftest import collect_turn_events, load_env, login_access_token

TAG = "e2e-plugin-metrics"
PROMPT = "用一句话回答：1+1 等于几？不要调用任何工具。"


def _pick_model(catalog: dict) -> tuple[str, str]:
    default = catalog.get("default") or {}
    provider, model = default.get("provider"), default.get("model")
    if provider and model:
        return provider, model
    for p in catalog.get("providers", []):
        if p.get("models"):
            return p["id"], p["models"][0]
    raise LookupError("无可用模型")


@pytest.mark.asyncio
async def test_chat_turn_metrics_flow_through_plugins() -> None:
    env = load_env()
    base = f"http://{env.get('HOST', '127.0.0.1')}:{env.get('PORT', '18080')}"
    sid = ""
    async with httpx.AsyncClient(base_url=base, timeout=180.0) as client:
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

        created = await client.post(
            "/api/v1/chat/sessions",
            json={
                "title": f"{TAG}-{uuid.uuid4().hex[:6]}",
                "provider": provider,
                "model": model,
                "agent_id": "default",
            },
        )
        assert created.status_code == 200, created.text
        sid = created.json()["id"]

        frames = await collect_turn_events(
            client,
            sid,
            {
                "content": PROMPT,
                "thinking_enabled": False,
                "web_search_enabled": False,
                "mentions": [],
                "attachment_ids": [],
            },
        )

        names = [name for name, _ in frames]
        assert "done" in names, f"回合必须以 done 收尾: {names}"
        assert "error" not in names, f"不应出现 error 帧: {frames}"

        done = next(data for name, data in frames if name == "done")
        usage = done.get("usage")
        assert isinstance(usage, dict), done
        # 计费：真实 LLM 调用必须产出 token 用量（禁止假 0）
        assert isinstance(usage.get("total_tokens"), int) and usage["total_tokens"] > 0, usage
        assert isinstance(usage.get("prompt_tokens"), int) and usage["prompt_tokens"] > 0, usage
        # 耗时：插件 before/after_run 提供的回合耗时
        assert isinstance(done.get("duration_ms"), int) and done["duration_ms"] >= 0, done
        # 首字时延：插件 on_event_callback 记录
        assert isinstance(done.get("first_token_ms"), int) and done["first_token_ms"] >= 0, done

        # 观测落库口径：done 帧的用量/耗时经 chat_service 写入 observation_turns。
        # done 帧先于后台任务的 obs.end_ok 提交，故轮询等落库（最多 ~5s）。
        row = None
        for _ in range(25):
            turns = await client.get(
                "/api/v1/observability/turns",
                params={"q": sid, "limit": 10},
            )
            assert turns.status_code == 200, turns.text
            rows = [r for r in turns.json().get("items", []) if r.get("session_id") == sid]
            if rows and rows[0].get("total_tokens") is not None:
                row = rows[0]
                break
            import asyncio

            await asyncio.sleep(0.2)
        assert row is not None, f"观测行未落库: {turns.json()}"
        assert row.get("total_tokens") == usage["total_tokens"], (row, usage)
        assert isinstance(row.get("duration_ms"), int) and row["duration_ms"] >= 0, row
        assert isinstance(row.get("first_token_ms"), int) and row["first_token_ms"] >= 0, row
    # 清理：只删本次造的会话（级联删消息/观测）
    if sid:
        async with httpx.AsyncClient(base_url=base, timeout=60.0) as client:
            token = await login_access_token(client, env)
            client.headers["Authorization"] = f"Bearer {token}"
            await client.delete(f"/api/v1/chat/sessions/{sid}")


@pytest.mark.asyncio
async def test_tool_call_truncation_and_duration_via_plugins() -> None:
    """真实工具调用：run_python 返回 5000 字符 → 插件截断到助理上限，工具耗时有效。

    验证 after_tool_callback（截断）与 on_event_callback（工具耗时）在真实链路上生效。
    """
    import asyncio

    env = load_env()
    base = f"http://{env.get('HOST', '127.0.0.1')}:{env.get('PORT', '18080')}"
    agent_name = f"{TAG}-agent-{uuid.uuid4().hex[:6]}"
    sid = ""
    async with httpx.AsyncClient(base_url=base, timeout=180.0) as client:
        if (await client.get("/healthz")).status_code != 200:
            pytest.skip("后端未就绪")
        token = await login_access_token(client, env)
        client.headers["Authorization"] = f"Bearer {token}"

        catalog = await client.get("/api/v1/aiops/models")
        if catalog.status_code != 200:
            pytest.skip("无模型目录")
        try:
            provider, model = _pick_model(catalog.json())
        except LookupError as exc:
            pytest.skip(str(exc))

        # 自定义助理：只挂 run_python，工具结果上限压到最小值 1000
        created_agent = await client.post(
            "/api/v1/agents/custom",
            json={
                "name": agent_name,
                "display_name": "插件e2e工具助理",
                "description": "e2e 测试助理",
                "when_to_use": "仅测试",
                "system_prompt": "用户要求打印时用 run_python 工具，禁止心算或直接写结果。",
                "critical_reminder": "必须调用工具",
                "allowed_tools": [],
                "disallowed_tools": [],
                "permission_mode": "",
                "model": "",
                "max_turns": 0,
                "max_tool_result_chars": 1000,
                "context_compaction_threshold": 0,
                "output_format": "free",
                "knowledge_scope": {"paths": [], "doc_ids": []},
                "skills": [],
                "builtin_tools": ["run_python"],
            },
        )
        assert created_agent.status_code == 200, created_agent.text

        try:
            session = await client.post(
                "/api/v1/chat/sessions",
                json={
                    "title": f"{TAG}-tool-{uuid.uuid4().hex[:6]}",
                    "provider": provider,
                    "model": model,
                    "agent_id": agent_name,
                },
            )
            assert session.status_code == 200, session.text
            sid = session.json()["id"]

            frames = await collect_turn_events(
                client,
                sid,
                {
                    "content": "调用 run_python 工具执行 print('X'*5000)。必须调用工具。",
                    "thinking_enabled": False,
                    "web_search_enabled": False,
                    "mentions": [],
                    "attachment_ids": [],
                },
            )
            names = [name for name, _ in frames]
            assert "done" in names, names
            assert "error" not in names, frames

            tool_ends = [data for name, data in frames if name == "tool_end"]
            assert tool_ends, f"应产生工具调用: {names}"
            run = next(t for t in tool_ends if t.get("name") == "run_python")
            # 工具耗时由插件 on_event_callback 记录（真沙盒执行约数秒）
            assert isinstance(run.get("duration_ms"), int) and run["duration_ms"] > 0, run
            # 工具结果被 after_tool_callback 截断（原 5000 字符，上限 1000）
            result_text = json.dumps(run.get("result"), ensure_ascii=False)
            assert "truncated by tool result budget" in result_text, result_text[:200]
            assert len(result_text) < 5000, len(result_text)
        finally:
            if sid:
                await client.delete(f"/api/v1/chat/sessions/{sid}")
            deleted = await client.delete(f"/api/v1/agents/custom/{agent_name}")
            assert deleted.status_code == 200, deleted.text
