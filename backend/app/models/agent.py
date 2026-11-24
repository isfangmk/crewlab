"""用户自定义智能体配置表。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import AwareDateTime, Base, TenantScopedMixin


class UserAgent(TenantScopedMixin, Base):
    """用户自定义助理；内置 default 不落库。"""

    __tablename__ = "user_agents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_useragent_tenant_name"),
        {"sqlite_autoincrement": True},
    )

    # name 是助理唯一标识；display_name 是面向用户的显示名称
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    display_name: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default=""
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    when_to_use: Mapped[str] = mapped_column(Text, nullable=False)
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    critical_reminder: Mapped[str] = mapped_column(Text, nullable=False)
    allowed_tools_json: Mapped[str] = mapped_column(Text, nullable=False)
    disallowed_tools_json: Mapped[str] = mapped_column(Text, nullable=False)
    permission_mode: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(256), nullable=False)
    max_turns: Mapped[int] = mapped_column(Integer, nullable=False)
    # 工具结果回喂模型的字符上限；NULL = 继承全局默认（治理：防超大结果撑爆上下文）
    max_tool_result_chars: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 上下文压缩触发 token 阈值；NULL = 继承全局默认，0 = 关闭压缩
    # （治理：长会话多轮工具结果累积撑爆上下文时由 ADK 事件压缩兜底）
    context_compaction_threshold: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 输出格式约束：free / json / checklist，运行时由服务端生成固定文案
    output_format: Mapped[str] = mapped_column(
        String(32), nullable=False, default="free", server_default="free"
    )
    # 知识范围：{"paths": [...], "doc_ids": [...]}，空 = 继承全部知识库
    knowledge_scope_json: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default='{"paths": [], "doc_ids": []}',
        server_default='{"paths": [], "doc_ids": []}',
    )
    # 勾选的技能 key JSON 数组；'[]' = 不装配任何技能
    skills_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default="[]"
    )
    # 勾选的内置工具名 JSON 数组；名单即装配范围，'[]' = 不装配任何内置工具
    builtin_tools_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default="[]"
    )
    created_at: Mapped[datetime] = mapped_column(
        AwareDateTime(), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        AwareDateTime(),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
