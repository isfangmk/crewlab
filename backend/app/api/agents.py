"""助理列表与用户自定义助理 CRUD。"""

from __future__ import annotations

import json
from fastapi import APIRouter, Body, Depends, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_auth, require_not_viewer
from app.db import get_db
from app.services.agent import agent_service
from app.services.knowledge.knowledge_scope import KnowledgeScope, parse_scope, validate_scope
from app.services.mcp import mcp_service
from app.services.observability.audit_service import write_audit
from app.services.platform.auth_service import AuthUser

router = APIRouter(tags=["agents"])

class KnowledgeScopeInput(BaseModel):
    """助理可用的知识范围：知识库目录与文档 id 的并集。"""

    paths: list[str] = Field(default_factory=list, description="可用的知识库目录路径列表；为空表示不按目录限定")
    doc_ids: list[str] = Field(default_factory=list, description="可用的文档 id 列表；为空表示不额外指定文档")


class UserAgentInput(BaseModel):
    """用户自定义助理的完整配置请求体。"""

    name: str | None = Field(
        default=None,
        description="助理唯一标识，用于接口与会话引用；创建后不可修改",
    )
    display_name: str = Field(
        min_length=1,
        max_length=64,
        description="面向用户的显示名称，可使用中文；不参与运行时标识",
    )
    description: str = Field(min_length=1, description="助理用途说明，至少 1 字")
    when_to_use: str = Field(description="何时使用该助理的说明，描述其适用场景")
    system_prompt: str = Field(min_length=1, description="系统提示词，定义助理角色与行为，至少 1 字")
    critical_reminder: str = Field(description="必须遵守的额外提醒；留空表示没有")
    allowed_tools: list[str] = Field(description="允许使用的 MCP 工具名列表；空数组不挂载任何 MCP（内置工具始终常驻，不在此列）")
    disallowed_tools: list[str] = Field(description="禁止使用的工具名列表；空数组表示不额外禁用")
    permission_mode: str = Field(description="权限模式：read-only 只读，空串为默认（不额外限制）")
    model: str = Field(description="运行时使用的模型标识")
    max_turns: int = Field(description="最大推理轮数；0 表示不限轮数，不能为负数")
    # 治理：工具结果回喂模型的字符上限；null/缺省 = 继承全局默认
    max_tool_result_chars: int | None = Field(default=None, description="工具结果回喂模型的字符上限；留空继承全局默认")
    # 治理：上下文压缩触发 token 阈值；null = 继承全局默认，0 = 关闭
    context_compaction_threshold: int | None = Field(default=None, description="上下文压缩触发的 token 阈值；留空继承全局默认，0 关闭")
    output_format: str = Field(description="输出格式：free 自由文本、json JSON 对象、checklist 清单")
    knowledge_scope: KnowledgeScopeInput = Field(description="助理可访问的知识范围")
    # 技能 key 列表；空数组 = 不装配任何技能
    skills: list[str] = Field(default_factory=list, description="要装配的技能 key 列表；空数组不装配任何技能")
    # 勾选的内置工具名；缺省 = 全部；空数组 = 不装配任何内置工具
    builtin_tools: list[str] = Field(
        default_factory=lambda: agent_service.all_builtin_tool_names(),
        description="要装配的内置工具名列表；缺省装配全部，空数组不装配任何内置工具",
    )


def _agent_audit_detail(agent: object) -> dict:
    """审计只记录装配结果，不落 system_prompt 全文（可能很长且含业务语料）。"""

    scope = getattr(agent, "knowledge_scope")
    return {
        "display_name": getattr(agent, "display_name"),
        "model": getattr(agent, "model"),
        "permission_mode": getattr(agent, "permission_mode"),
        "max_turns": getattr(agent, "max_turns"),
        "max_tool_result_chars": getattr(agent, "max_tool_result_chars", None),
        "context_compaction_threshold": getattr(agent, "context_compaction_threshold", None),
        "tools": list(getattr(agent, "tools")),
        "disallowed_tools": list(getattr(agent, "disallowed_tools")),
        "system_prompt_chars": len(getattr(agent, "system_prompt")),
        "output_format": getattr(agent, "output_format"),
        "knowledge_scope_paths": list(scope.paths),
        "knowledge_scope_docs": len(scope.doc_ids),
        "skills": getattr(agent, "skills"),
    }


async def _resolve_agent_scope(
    db: AsyncSession, body: UserAgentInput
) -> KnowledgeScope:
    """解析并校验知识范围；不存在的目录/文档直接 400，不做静默降级。"""

    scope = parse_scope(
        {
            "paths": body.knowledge_scope.paths,
            "doc_ids": body.knowledge_scope.doc_ids,
        }
    )
    try:
        await validate_scope(db, scope)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return scope


async def _resolve_agent_tools(
    db: AsyncSession, body: UserAgentInput
) -> tuple[list[str], list[str]]:
    """校验技能与内置工具勾选；工具白名单按原样透传。"""

    try:
        agent_service.validate_builtin_tool_names(body.builtin_tools)
        return await agent_service.validate_skill_binding(
            db,
            body.skills,
            body.allowed_tools,
            body.disallowed_tools,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except TypeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _wire_with_counts(db: AsyncSession, agents: list) -> list[dict]:
    """批量组装助理响应：一次查目录，算出各自挂载的 MCP Server 数。"""

    available = await mcp_service.available_server_names(db)
    return [
        agent_service.agent_to_wire(
            a, mcp_servers=agent_service.mcp_server_count(a, available)
        )
        for a in agents
    ]


@router.get("/agents")
async def list_agents(
    db: AsyncSession = Depends(get_db),
    _user: str = Depends(require_auth),
) -> dict:
    """列出全部助理（内置 + 用户自定义）。"""

    items = await agent_service.list_agents(db)
    out = await _wire_with_counts(db, items)
    return {"items": out, "total": len(out)}


@router.get("/agents/{name}")
async def get_agent(
    name: str = Path(description="要获取的助理 name（先通过列表获取）"),
    db: AsyncSession = Depends(get_db),
    _user: str = Depends(require_auth),
) -> dict:
    """按 name 获取单个助理详情。"""

    try:
        agent = await agent_service.get_agent(db, name)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    available = await mcp_service.available_server_names(db)
    return agent_service.agent_to_wire(
        agent, mcp_servers=agent_service.mcp_server_count(agent, available)
    )


@router.post("/agents/custom")
async def create_user_agent(
    body: UserAgentInput = Body(description="新助理的完整配置；name 必填且创建后不可改"),
    db: AsyncSession = Depends(get_db),
    user: AuthUser = Depends(require_not_viewer),
) -> dict:
    """新建用户自定义助理。"""

    if body.name is None or body.name == "":
        raise HTTPException(status_code=400, detail="创建助理必须提供 name")
    scope = await _resolve_agent_scope(db, body)
    allowed_tools, disallowed_tools = await _resolve_agent_tools(db, body)
    try:
        agent = await agent_service.create_user_agent(
            db,
            name=body.name,
            display_name=body.display_name,
            description=body.description,
            when_to_use=body.when_to_use,
            system_prompt=body.system_prompt,
            critical_reminder=body.critical_reminder,
            allowed_tools=allowed_tools,
            disallowed_tools=disallowed_tools,
            permission_mode=body.permission_mode,
            model=body.model,
            max_turns=body.max_turns,
            max_tool_result_chars=body.max_tool_result_chars,
            context_compaction_threshold=body.context_compaction_threshold,
            output_format=body.output_format,
            knowledge_scope=scope,
            skills=body.skills,
            builtin_tools=body.builtin_tools,
        )
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await write_audit(
        actor_user_id=user.id,
        action="agent.create",
        resource_type="agent",
        resource_id=agent.name,
        detail=_agent_audit_detail(agent),
    )
    available = await mcp_service.available_server_names(db)
    return agent_service.agent_to_wire(
        agent, mcp_servers=agent_service.mcp_server_count(agent, available)
    )


@router.patch("/agents/custom/{name}")
async def update_user_agent(
    name: str = Path(description="要更新的助理 name"),
    body: UserAgentInput = Body(description="助理的完整新配置"),
    db: AsyncSession = Depends(get_db),
    user: AuthUser = Depends(require_not_viewer),
) -> dict:
    """按 name 更新用户自定义助理。"""

    scope = await _resolve_agent_scope(db, body)
    allowed_tools, disallowed_tools = await _resolve_agent_tools(db, body)
    try:
        agent = await agent_service.update_user_agent(
            db,
            name,
            display_name=body.display_name,
            description=body.description,
            when_to_use=body.when_to_use,
            system_prompt=body.system_prompt,
            critical_reminder=body.critical_reminder,
            allowed_tools=allowed_tools,
            disallowed_tools=disallowed_tools,
            permission_mode=body.permission_mode,
            model=body.model,
            max_turns=body.max_turns,
            max_tool_result_chars=body.max_tool_result_chars,
            context_compaction_threshold=body.context_compaction_threshold,
            output_format=body.output_format,
            knowledge_scope=scope,
            skills=body.skills,
            builtin_tools=body.builtin_tools,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await write_audit(
        actor_user_id=user.id,
        action="agent.update",
        resource_type="agent",
        resource_id=agent.name,
        detail=_agent_audit_detail(agent),
    )
    available = await mcp_service.available_server_names(db)
    return agent_service.agent_to_wire(
        agent, mcp_servers=agent_service.mcp_server_count(agent, available)
    )


@router.delete("/agents/custom/{name}")
async def delete_user_agent_custom(
    name: str = Path(description="要删除的用户助理 name"),
    db: AsyncSession = Depends(get_db),
    user: AuthUser = Depends(require_not_viewer),
) -> None:
    """按 name 删除用户自定义助理及其版本快照。"""

    try:
        await agent_service.delete_user_agent(db, name)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await write_audit(
        actor_user_id=user.id,
        action="agent.delete",
        resource_type="agent",
        resource_id=name,
    )


@router.delete("/agents/{name}")
async def delete_agent(
    name: str = Path(description="要删除的助理 name"),
    db: AsyncSession = Depends(get_db),
    user: AuthUser = Depends(require_not_viewer),
) -> None:
    """按 name 删除助理，内置助理不允许删除。"""

    try:
        await agent_service.delete_user_agent(db, name)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await write_audit(
        actor_user_id=user.id,
        action="agent.delete",
        resource_type="agent",
        resource_id=name,
    )
