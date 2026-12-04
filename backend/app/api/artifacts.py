"""会话 Artifact 的列表与下发。"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Path
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_auth
from app.db import get_db
from app.models.artifact import Artifact
from app.request_context import tenant_id_var
from app.services.chat import artifact_service, share_service

router = APIRouter(tags=["artifacts"])


def _content_disposition(filename: str) -> str:
    """RFC 5987 形式的下载文件名头。

    HTTP 头只允许 Latin-1，中文文件名直接塞进 filename="…" 会 500；
    前端 parseContentDisposition 已按 filename*=utf-8'' 解析。
    """

    return f"attachment; filename*=utf-8''{quote(filename)}"


def _download_response(row: Artifact) -> Response:
    """产出物下载响应：文件给原始字节，图表/表格给 JSON 文本。"""

    try:
        content, media_type, filename = artifact_service.get_bytes(row)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": _content_disposition(filename)},
    )


@router.get("/chat/sessions/{session_id}/artifacts")
async def list_session_artifacts(
    session_id: str = Path(description="会话 id，列出该会话下的全部产出物"),
    db: AsyncSession = Depends(get_db),
    _user: str = Depends(require_auth),
) -> dict:
    """会话内全部产出物（Artifacts 侧栏数据源），按时间正序。"""

    rows = await artifact_service.list_by_session(db, session_id)
    return {"items": [artifact_service.artifact_to_wire(r) for r in rows]}


@router.get("/artifacts/{artifact_id}/download")
async def download_artifact(
    artifact_id: str = Path(description="要下载的产出物 id"),
    db: AsyncSession = Depends(get_db),
    _user: str = Depends(require_auth),
) -> Response:
    """下发产出物：文件给原始字节，图表/表格给 JSON 文本。"""

    try:
        row = await artifact_service.get_artifact(db, artifact_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _download_response(row)


@router.get("/chat/shares/{token}/artifacts/{artifact_id}/download")
async def download_shared_artifact(
    token: str = Path(description="只读分享令牌，令牌解析出的会话必须拥有该产出物"),
    artifact_id: str = Path(description="要下载的产出物 id"),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """只读分享页的产出物下载：令牌解析出的会话必须拥有该 Artifact。"""

    # 公开端点无鉴权：快照中间件置的 None，resolve_share 会显式设为分享租户，
    # 读完在 finally 恢复，避免租户上下文泄漏到后续请求。
    tenant_token = tenant_id_var.set(tenant_id_var.get())
    try:
        session_id, _tenant_id = await share_service.resolve_share(db, token)
        row = await artifact_service.get_artifact(db, artifact_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    finally:
        tenant_id_var.reset(tenant_token)
    if row.session_id != session_id:
        raise HTTPException(status_code=404, detail="Artifact 不存在")
    return _download_response(row)


@router.get("/artifacts/{artifact_id}")
async def get_artifact(
    artifact_id: str = Path(description="要查看的产出物 id"),
    db: AsyncSession = Depends(get_db),
    _user: str = Depends(require_auth),
) -> dict:
    """单个产出物的结构化字段（前端预览用）。"""

    try:
        row = await artifact_service.get_artifact(db, artifact_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return artifact_service.artifact_to_wire(row)


@router.get("/artifacts/{artifact_id}/payload")
async def get_artifact_payload(
    artifact_id: str = Path(description="要取 payload 原文的产出物 id"),
    db: AsyncSession = Depends(get_db),
    _user: str = Depends(require_auth),
) -> Response:
    """产出物的 payload 原文（JSON 文本），前端渲染图表时直接取。"""

    try:
        row = await artifact_service.get_artifact(db, artifact_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(
        content=row.payload_json or "{}",
        media_type="application/json",
    )
