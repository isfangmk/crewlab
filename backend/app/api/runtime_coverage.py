"""运行时覆盖率查询（仅在 coverage 启动模式下有数据）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import require_auth
from app.services import runtime_coverage

router = APIRouter(tags=["runtime-coverage"])


@router.get("/runtime-coverage")
async def get_coverage(_user: str = Depends(require_auth)) -> dict:
    """覆盖率汇总；未以 coverage 模式启动时返回 enabled=false。"""

    snapshot = runtime_coverage.snapshot()
    if snapshot is None:
        return {"enabled": False}
    return {"enabled": True, "coverage": snapshot}


@router.get("/runtime-coverage/file")
async def get_coverage_file(path: str, _user: str = Depends(require_auth)) -> dict:
    """单文件逐行明细。覆盖率未启用或文件不存在时 404。"""

    detail = runtime_coverage.file_detail(path)
    if detail is None:
        raise HTTPException(status_code=404, detail="覆盖率未启用或文件不存在")
    return detail


@router.delete("/runtime-coverage/file")
async def reset_coverage_file(path: str, _user: str = Depends(require_auth)) -> dict:
    """清空单文件累计覆盖；覆盖率未启用或文件不存在时 404。"""

    if not runtime_coverage.reset_file(path):
        raise HTTPException(status_code=404, detail="覆盖率未启用或文件不存在")
    return {"ok": True}
