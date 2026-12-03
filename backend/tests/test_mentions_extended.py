"""@ 提及扩展到 技能/工作流/助理/会话：检索过滤 + hydrate 注入 + 非法类型。"""

from __future__ import annotations

import json
import uuid

import pytest

from app.db import SessionLocal
from app.models.agent import UserAgent
from app.models.chat import ChatSession
from app.models.knowledge import KnowledgeDoc
from app.models.mcp import McpServer
from app.models.skill import UserSkill
from app.models.workflow import Workflow
from app.services.chat.chat_service import _hydrate_mentions
from app.services.chat.mention_service import MENTION_TYPES, search_mentions

TAG = f"mention-{uuid.uuid4().hex[:8]}"


@pytest.mark.asyncio
async def test_mention_types_and_search_hydrate() -> None:
    """四类新提及可检索、可 hydrate；会话按属主过滤；非法类型显式失败。"""

    owner = 930001
    other = 930002
    # skill key 必须是 kebab-case（Frontmatter 校验），下划线会被 builtin_default_agent
    # 解析 frontmatter 时抛错，污染后续所有 create_session。
    skill_key = f"skill-{TAG}"
    wf_name = f"wf-{TAG}"
    agent_name = f"agent-{TAG}"
    doc_id = f"doc-{TAG}"
    srv_name = f"srv-{TAG}"
    sid = f"s-{TAG}"
    sid_other = f"s-other-{TAG}"

    async with SessionLocal() as db:
        db.add(
            KnowledgeDoc(
                id=doc_id,
                source_type="upload",
                title=f"{TAG} 文档",
                content="x",
                path=f"{TAG}.md",
                tags=[],
            )
        )
        db.add(
            McpServer(
                name=srv_name,
                transport="http",
                endpoint=f"https://example.com/{TAG}",
                # 只用于 @ 检索测试，不启用：避免污染 workflow catalog（会探测工具缓存）
                enabled=False,
            )
        )
        db.add(
            UserSkill(
                key=skill_key,
                description=f"{TAG} 技能描述",
                risk="safe",
                skill_group="other",
                # risk 从 metadata_json 读（不是 risk 列），缺了会让 list_skill_entries 报错
                metadata_json=json.dumps({"risk": "safe", "group": "other"}),
                instructions="x",
                preapproved_tools="",
            )
        )
        wf = Workflow(
            name=wf_name,
            description=f"{TAG} 工作流描述",
            definition_json="{}",
            published_definition_json="",
        )
        db.add(wf)
        db.add(
            UserAgent(
                name=agent_name,
                display_name=f"{TAG}助理",
                description=f"{TAG} 助理描述",
                when_to_use="x",
                system_prompt="x",
                critical_reminder="",
                allowed_tools_json="[]",
                disallowed_tools_json="[]",
                permission_mode="default",
                model="m",
                max_turns=5,
            )
        )
        db.add(
            ChatSession(
                id=sid,
                title=f"{TAG} 我的会话",
                provider="p",
                model="m",
                adk_user_id=str(owner),
                owner_user_id=owner,
            )
        )
        db.add(
            ChatSession(
                id=sid_other,
                title=f"{TAG} 他人会话",
                provider="p",
                model="m",
                adk_user_id=str(other),
                owner_user_id=other,
            )
        )
        await db.commit()
        await db.refresh(wf)
        wf_id = str(wf.id)

    assert MENTION_TYPES == {"file", "server", "skill", "workflow", "agent", "session"}

    async with SessionLocal() as db:
        files = await search_mentions(db, q=TAG, mention_type="file", limit=10)
        assert any(f["id"] == doc_id for f in files)

        servers = await search_mentions(db, q=TAG, mention_type="server", limit=10)
        assert any(s["id"] == srv_name for s in servers)

        skills = await search_mentions(db, q=TAG, mention_type="skill", limit=10)
        assert any(s["id"] == skill_key for s in skills)

        workflows = await search_mentions(db, q=TAG, mention_type="workflow", limit=10)
        assert any(w["id"] == wf_id for w in workflows)

        agents = await search_mentions(db, q=TAG, mention_type="agent", limit=10)
        assert any(a["id"] == agent_name for a in agents)

        sessions = await search_mentions(
            db, q=TAG, mention_type="session", limit=10, owner_user_id=owner
        )
        assert all(s["id"] == sid for s in sessions)  # 跨用户会话被过滤

        # 非法类型
        with pytest.raises(ValueError, match="不支持的 type"):
            await search_mentions(db, q="x", mention_type="bogus", limit=10)

        # hydrate：四类都能注入真实对象元数据
        ctx = await _hydrate_mentions(
            db,
            [
                {"type": "file", "id": doc_id},
                {"type": "server", "id": srv_name},
                {"type": "skill", "id": skill_key},
                {"type": "workflow", "id": wf_id},
                {"type": "agent", "id": agent_name},
                {"type": "session", "id": sid},
            ],
        )
        assert "[知识库文档]" in ctx and f"{TAG} 文档" in ctx
        assert "[MCP Server]" in ctx and srv_name in ctx
        assert "[技能]" in ctx and skill_key in ctx
        assert "[工作流]" in ctx and wf_name in ctx
        assert "[助理]" in ctx and f"{TAG}助理" in ctx
        assert "[会话]" in ctx and sid in ctx

        # hydrate 查不到显式失败；非法类型显式失败
        with pytest.raises(LookupError, match="技能不存在"):
            await _hydrate_mentions(db, [{"type": "skill", "id": "no-such"}])
        with pytest.raises(ValueError, match="不支持的提及类型"):
            await _hydrate_mentions(db, [{"type": "bogus", "id": "x"}])
