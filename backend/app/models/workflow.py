"""工作流持久化表：定义、运行、节点执行记录。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ForeignKey, Integer, String, Text, func, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import AwareDateTime, Base, TenantScopedMixin


class Workflow(TenantScopedMixin, Base):
    """工作流的画布定义与版本。"""

    __tablename__ = "workflows"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_workflow_tenant_name"), { "sqlite_autoincrement": True })
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 画布定义（ADK 图结构）：nodes / edges / start
    definition_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # 最近一次发布时的画布快照：发布后继续改草稿也不影响它，
    # 列表页与运行详情「再次运行」跑的就是这一份。空串表示从未发布过。
    published_definition_json: Mapped[str] = mapped_column(
        Text, nullable=False, default=""
    )
    # draft | published：画布改动一律落在 draft，只有发布才转 published
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft")
    # 发布版本号：只有发布才 +1，草稿保存不动它
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 最近一次发布的时间；NULL 表示从未发布过（首次发布沿用初始版本号）
    published_at: Mapped[datetime | None] = mapped_column(
        AwareDateTime(), nullable=True
    )
    # 最近一次保存时的校验结果："" 表示未校验；否则是校验错误信息
    validation_error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        AwareDateTime(), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        AwareDateTime(),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class WorkflowRun(TenantScopedMixin, Base):
    """一次工作流执行。"""

    __tablename__ = "workflow_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    __table_args__ = {"sqlite_autoincrement": True}
    workflow_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("workflows.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # 对外展示与日志对照用的运行标识
    run_uid: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    # 运行时的定义快照：节点被删除后仍能回看这次运行
    definition_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    workflow_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 发起这次运行时选用的定义来源：draft | published。版本号相同也可能是草稿，
    # 光看 workflow_version 分不出跑的是已发布版本还是未发布的改动。
    workflow_status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    # running | succeeded | failed | waiting | stopped
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="running")
    trigger: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")
    triggered_by: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    # 运行时传入的输入（ADK START 的 node_input）
    input_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    output_json: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        AwareDateTime(), server_default=func.now(), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(AwareDateTime(), nullable=True)


class WorkflowNodeRun(TenantScopedMixin, Base):
    """单个节点的执行记录（ADK 静态图节点每次执行一行）。"""

    __tablename__ = "workflow_node_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    __table_args__ = {"sqlite_autoincrement": True}
    run_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("workflow_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    node_id: Mapped[str] = mapped_column(String(128), nullable=False)
    # ADK 节点类型：agent | function | join | start
    node_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    # 同一节点在图里第几次执行（循环节点会大于 1）
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # succeeded | failed
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="succeeded")
    # 节点本次执行看到的状态快照（即它的「输入」），供面板对照输入与输出
    input_json: Mapped[str] = mapped_column(Text, nullable=False, default="")
    output_json: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 条件分支 / 循环节点选中的 route；其他节点为空
    route: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        AwareDateTime(), server_default=func.now(), nullable=False
    )