"""沙盒执行记录 API：列表、详情、概览。

执行记录是「谁在沙盒里跑了什么、结果如何」的账本：
对话里的技能脚本、工作流里的代码节点都在这里。
"""

from __future__ import annotations

import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_auth
from app.db import get_db
from app.services.platform.auth_service import AuthUser
from app.services.sandbox import sandbox_query_service, sandbox_service

logger = logging.getLogger(__name__)

router = APIRouter(tags=["sandbox"])


class SandboxExecutionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    source: str
    source_ref: str
    session_id: str
    workflow_run_id: str
    language: str
    image: str
    network_enabled: bool
    code: str
    stdout: str
    stderr: str
    exit_code: int | None
    status: str
    error: str | None
    duration_ms: int
    started_at: str | None
    finished_at: str | None


class SandboxExecutionListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[SandboxExecutionOut]
    total: int


class SandboxSummaryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total: int
    by_source: dict[str, int]
    by_status: dict[str, int]
    avg_duration_ms: int


@router.get("/sandbox/executions", response_model=SandboxExecutionListOut)
async def list_sandbox_executions(
    q: str | None = Query(default=None, description="按代码或错误关键字模糊筛选"),
    source: str | None = Query(default=None, description="按来源筛选，如 chat/workflow/manual"),
    status: str | None = Query(default=None, description="按执行状态筛选，如 success/error"),
    session_id: str | None = Query(default=None, description="按会话 id 筛选；留空不过滤"),
    workflow_run_id: str | None = Query(default=None, description="按工作流运行 id 筛选；留空不过滤"),
    started_from: datetime | None = Query(default=None, description="只返回开始时间不早于此值的记录"),
    started_to: datetime | None = Query(default=None, description="只返回开始时间不晚于此值的记录"),
    sort_by: str = Query(default="started_at", description="排序字段，如 started_at/duration_ms"),
    sort_order: str = Query(default="desc", description="排序方向：desc 倒序，asc 正序"),
    limit: int = Query(default=50, ge=1, le=200, description="每页条数，1-200"),
    offset: int = Query(default=0, ge=0, description="分页偏移量，从 0 开始"),
    db: AsyncSession = Depends(get_db),
    _user: AuthUser = Depends(require_auth),
) -> SandboxExecutionListOut:
    """分页列出沙盒执行记录（含筛选与排序），total 为筛选后的总数。"""

    try:
        rows, total = await sandbox_query_service.list_executions(
            db,
            q=q,
            source=source,
            status=status,
            session_id=session_id,
            workflow_run_id=workflow_run_id,
            started_from=started_from,
            started_to=started_to,
            sort_by=sort_by,
            sort_order=sort_order,
            limit=limit,
            offset=offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return SandboxExecutionListOut(
        items=[
            SandboxExecutionOut(**sandbox_service.execution_to_wire(row)) for row in rows
        ],
        total=total,
    )


@router.get("/sandbox/executions/{execution_id}", response_model=SandboxExecutionOut)
async def get_sandbox_execution(
    execution_id: str = Path(description="要获取详情的沙盒执行记录 id"),
    db: AsyncSession = Depends(get_db),
    _user: AuthUser = Depends(require_auth),
) -> SandboxExecutionOut:
    """按 id 获取单条沙盒执行记录详情（含代码与标准输出/错误）。"""

    try:
        row = await sandbox_query_service.get_execution(db, execution_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return SandboxExecutionOut(**sandbox_service.execution_to_wire(row))


@router.get("/sandbox/summary", response_model=SandboxSummaryOut)
async def sandbox_summary(
    db: AsyncSession = Depends(get_db),
    _user: AuthUser = Depends(require_auth),
) -> SandboxSummaryOut:
    """汇总沙盒执行记录：总数、按来源/状态分布与平均耗时。"""

    return SandboxSummaryOut(**await sandbox_query_service.summarize(db))
