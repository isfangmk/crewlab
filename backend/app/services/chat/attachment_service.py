"""会话图片附件：上传 / 读取 / 列表。"""

from __future__ import annotations

import base64
import logging
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.attachment import ChatAttachment

logger = logging.getLogger(__name__)

# 对话附件 MIME：图片 + 技能 zip 包
ALLOWED_MIME_TYPES: frozenset[str] = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/webp",
        "application/zip",
        "application/x-zip-compressed",
    }
)
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024
MAX_ZIP_ATTACHMENT_BYTES = 32 * 1024 * 1024
ZIP_MIME_TYPES: frozenset[str] = frozenset(
    {"application/zip", "application/x-zip-compressed"}
)


def is_inline_image(mime_type: str) -> bool:
    """附件能否作为 inline 多模态 part 发给 Model。

    只有图片可 inline；zip 技能包是工具按 attachment_id 取用的，发给 LiteLlm 会
    因不支持其 MIME 直接报错，必须在组装 messages 前排除（单一判定入口）。
    """

    return mime_type not in ZIP_MIME_TYPES


def max_bytes_for_mime(mime_type: str) -> int:
    """按 mime 取附件上限：图片仍 5MB，zip 技能包放宽到 32MB。"""

    return MAX_ZIP_ATTACHMENT_BYTES if mime_type in ZIP_MIME_TYPES else MAX_ATTACHMENT_BYTES


def attachment_to_wire(row: ChatAttachment) -> dict:
    """附件对外字段；不含 data_url（体积大，单独按 id 取）。"""

    return {
        "id": row.id,
        "name": row.name,
        "mime_type": row.mime_type,
        "size": row.size,
        "created_at": row.created_at.isoformat(),
    }


def bytes_from_attachment(row: ChatAttachment) -> bytes:
    """从 data_url 解出原始字节；mime 必须与行内记录一致。"""

    prefix = f"data:{row.mime_type};base64,"
    if not row.data_url.startswith(prefix):
        raise ValueError(
            f"附件 data_url 与 mime 不一致 attachment_id={row.id} mime={row.mime_type}"
        )
    return base64.b64decode(row.data_url[len(prefix) :], validate=True)


def _validate_mime_type(mime_type: str) -> None:
    if not isinstance(mime_type, str) or mime_type == "":
        raise ValueError("缺少文件类型")
    if mime_type not in ALLOWED_MIME_TYPES:
        raise ValueError(
            f"不支持的文件类型: {mime_type}（仅支持 "
            + " / ".join(sorted(ALLOWED_MIME_TYPES))
            + "）"
        )


async def create_attachment(
    db: AsyncSession,
    *,
    session_id: str,
    name: str,
    mime_type: str,
    data: bytes,
) -> ChatAttachment:
    """保存一条图片附件。

    会话不存在必须失败；附件 id 供发消息时通过 attachment_ids 引用。
    """

    from app.services.chat.chat_service import get_session

    await get_session(db, session_id)
    if not isinstance(name, str) or name == "":
        raise ValueError("缺少文件名")
    _validate_mime_type(mime_type)
    if len(data) == 0:
        raise ValueError("文件内容为空")
    max_bytes = max_bytes_for_mime(mime_type)
    if len(data) > max_bytes:
        raise ValueError(f"文件超过上限: {len(data)} > {max_bytes} 字节")

    encoded = base64.b64encode(bytes(data)).decode("ascii")
    row = ChatAttachment(
        id=str(uuid4()),
        session_id=session_id,
        name=name,
        mime_type=mime_type,
        size=len(data),
        data_url=f"data:{mime_type};base64,{encoded}",
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    logger.info(
        "保存会话附件 id=%s session_id=%s name=%s mime=%s size=%s",
        row.id,
        session_id,
        name,
        mime_type,
        row.size,
    )
    return row


async def get_attachment(
    db: AsyncSession, session_id: str, attachment_id: str
) -> ChatAttachment:
    row = await db.get(ChatAttachment, attachment_id)
    if row is None or row.session_id != session_id:
        logger.warning("附件读取失败 session_id=%s attachment_id=%s 不存在或不属于该会话", session_id, attachment_id)
        raise LookupError(f"附件不存在: {attachment_id}")
    return row


async def list_attachments(
    db: AsyncSession, session_id: str
) -> list[ChatAttachment]:
    result = await db.scalars(
        select(ChatAttachment)
        .where(ChatAttachment.session_id == session_id)
        .order_by(ChatAttachment.created_at.asc())
    )
    return list(result.all())
