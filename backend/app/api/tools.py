"""内置 Tool 列表与手动运行 API（侧边栏 /tools）。"""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException, Path
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_auth, require_not_viewer
from app.db import get_db
from app.schemas.tools import (
    BuiltinToolGroupOut,
    BuiltinToolListOut,
    BuiltinToolOut,
    BuiltinToolRunIn,
    BuiltinToolRunOut,
)
from app.services.platform import builtin_tool_service
from app.services.platform.auth_service import AuthUser

router = APIRouter(tags=["tools"])


@router.get("/tools/builtin", response_model=BuiltinToolListOut)
async def list_builtin_tools(_user: str = Depends(require_auth)) -> BuiltinToolListOut:
    """列出全部内置 Tool 及其分组（侧边栏 /tools 使用）。"""

    items = [BuiltinToolOut(**row) for row in builtin_tool_service.list_builtin_tools()]
    groups = [
        BuiltinToolGroupOut(**row)
        for row in builtin_tool_service.list_builtin_tool_groups()
    ]
    return BuiltinToolListOut(items=items, groups=groups, total=len(items))


@router.post("/tools/builtin/{name}/run", response_model=BuiltinToolRunOut)
async def run_builtin_tool(
    name: str = Path(description="要运行的内置 Tool 名称"),
    body: BuiltinToolRunIn = Body(description="运行参数"),
    db: AsyncSession = Depends(get_db),
    user: AuthUser = Depends(require_not_viewer),
) -> BuiltinToolRunOut:
    """手动探测内置 Tool；与对话调用共用同一实现。"""

    try:
        payload = await builtin_tool_service.run_builtin_tool(db, name, body.params)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return BuiltinToolRunOut(**payload)
