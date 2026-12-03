"""任务列表与多智能体协作的会话级状态。

plan_items：模型声明的步骤及其执行状态，按会话维度跨回合保留。
collaboration_members：一次委派产生的子代理会话映射，供胶囊与右侧面板按会话恢复。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import AwareDateTime, Base, TenantScopedMixin


class PlanItem(TenantScopedMixin, Base):
    """计划步骤：会话级持久；status 状态机 todo→running→done/failed。"""

    __tablename__ = "plan_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    item_key: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    executor: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    # todo | running | done | failed
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="todo")
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        AwareDateTime(), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        AwareDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_plan_items_session_seq", "session_id", "seq"),
        Index("ix_plan_items_session_key", "session_id", "item_key"),
    )


class CollaborationMember(TenantScopedMixin, Base):
    """子代理会话映射：一次 delegate_task 的成员，status 随子回合收口更新。

    异步编排：dispatch_id 标识一次派发批次（用于「全部完成」判定）；result 边跑边落
    （失败/停止前的部分结论不丢）；stop_reason 对齐 ZCode（user/model/interrupted/provider）。
    """

    __tablename__ = "collaboration_members"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False
    )
    # 派发时先建行，子会话创建后回填；占位期为空（NULL 不过 FK 校验）。
    member_session_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=True
    )
    role: Mapped[str] = mapped_column(String(128), nullable=False)
    task: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 一次派发的批次 id：同批成员共享，用于判定「全部终态」与 supersede。
    dispatch_id: Mapped[str] = mapped_column(
        String(36), nullable=False, default="", server_default=""
    )
    # running | done | failed | stopped | superseded
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="running")
    # 边跑边落的结论（assistant 正文增量追加）；失败/停止前的部分结论也保留。
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # user | model | interrupted | provider（对齐 ZCode 的 stop 原因）
    stop_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 待执行的补充指令：主助理/用户在子代理运行中追加的要求。
    # 不走子会话队列：队列由 orchestrator 无条件消费，停止子代理后仍会把项取出
    # 把已停止的成员重新拉起。由成员协程自己取用，停止语义才成立。
    pending_instruction: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        AwareDateTime(), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        AwareDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_collab_members_parent", "parent_session_id", "created_at"),
        Index("ix_collab_members_dispatch", "dispatch_id", "status"),
    )
