"""技能脚本走沙盒执行器。

覆盖范围：
  - 技能脚本在容器里跑，stdout 与退出码如实交回 ADK；
  - 脚本报错时 stderr 与非零退出码要如实交回；
  - 沙盒不可用时必须失败，绝不能退回宿主机执行；
  - 执行记录要落一条 skill 来源的记录；
  - 技能跟随租户联网授权：联网档执行要落一条可筛审计（跨事件循环）。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.pool import NullPool

from app.adk_runtime.sandbox_code_executor import SandboxCodeExecutor, _session_id
from app.db import create_db_engine
from app.models.audit import AuditLog
from app.models.llm import AppSetting
from app.models.sandbox import SandboxExecution
from app.services.sandbox import sandbox_service


def _sandbox_available() -> bool:
    """沙盒是否可用；不可用就跳过用例。"""

    try:
        sandbox_service._sandbox_settings()
        sandbox_service._docker_client()
    except sandbox_service.SandboxUnavailable:
        return False
    return True


@pytest.fixture
def db_sessions():
    """返回执行记录专用的会话工厂。

    应用侧 _record_sessionmaker 已用 NullPool 引擎解决执行器自开事件循环
    与连接池跨循环复用的问题，这里直接复用应用侧工厂。
    """

    return sandbox_service._record_sessionmaker()


async def _set_network_enabled(enabled: bool | None) -> str | None:
    """显式设置本租户联网授权，返回原值供恢复，避免依赖 .env 的 seed。

    enabled=None 表示删除该配置项（恢复「缺配置」的初始状态）。
    """
    from app.config import get_settings

    engine = create_db_engine(get_settings().database_url, poolclass=NullPool)
    try:
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as db:
            row = await db.scalar(
                select(AppSetting).where(AppSetting.key == "sandbox.network_enabled")
            )
            original = row.value if row is not None else None
            if enabled is None:
                if row is not None:
                    await db.delete(row)
            else:
                value = "true" if enabled else "false"
                if row is None:
                    db.add(AppSetting(key="sandbox.network_enabled", value=value))
                else:
                    row.value = value
            await db.commit()
            return original
    finally:
        await engine.dispose()


def _invocation_context(session_id: str = "sess_skill_test"):
    """造一个最小的 invocation context。"""

    return SimpleNamespace(session=SimpleNamespace(id=session_id))


def _code_input(code: str):
    """造一个 CodeExecutionInput。"""

    from google.adk.code_executors.code_execution_utils import CodeExecutionInput

    return CodeExecutionInput(code=code, input_files=[], execution_id="exec-1")


def test_executor_rejects_stateful_and_optimize() -> None:
    """沙盒执行器不支持有状态与输入文件优化：这两个都会绕过容器语义。"""

    with pytest.raises(ValueError, match="不支持 stateful"):
        SandboxCodeExecutor(stateful=True)
    with pytest.raises(ValueError, match="不支持 optimize_data_file"):
        SandboxCodeExecutor(optimize_data_file=True)


def test_session_id_extraction_is_forgiving() -> None:
    """取不到会话 id 时留空，不能让记录因为缺上下文而写不进去。"""

    assert _session_id(_invocation_context("sess_1")) == "sess_1"
    assert _session_id(SimpleNamespace(session=None)) == ""
    assert _session_id(SimpleNamespace()) == ""


@pytest.mark.skipif(not _sandbox_available(), reason="沙盒环境不可用（Docker 未就绪）")
def test_skill_script_runs_in_sandbox(db_sessions) -> None:
    """技能脚本在容器里跑，输出如实交回。"""

    executor = SandboxCodeExecutor()
    result = executor.execute_code(
        _invocation_context(), _code_input("print('skill-ok')")
    )
    assert "skill-ok" in result.stdout
    assert result.exit_code == 0


@pytest.mark.skipif(not _sandbox_available(), reason="沙盒环境不可用（Docker 未就绪）")
def test_skill_script_failure_is_reported(db_sessions) -> None:
    """脚本报错时 stderr 与非零退出码要如实交回，不能当成功。"""

    executor = SandboxCodeExecutor()
    result = executor.execute_code(
        _invocation_context(),
        _code_input("import sys; sys.stderr.write('bad\\n'); raise SystemExit(2)"),
    )
    assert result.exit_code == 2
    assert "bad" in result.stderr


@pytest.mark.skipif(not _sandbox_available(), reason="沙盒环境不可用（Docker 未就绪）")
def test_skill_execution_is_recorded(db_sessions) -> None:
    """技能脚本的执行要落一条 skill 来源的记录。"""

    session_id = f"sess-skill-record-{uuid.uuid4().hex[:8]}"
    executor = SandboxCodeExecutor()
    result = executor.execute_code(
        _invocation_context(session_id), _code_input("print(1)")
    )
    assert result.exit_code == 0

    async def _read() -> list[SandboxExecution]:
        async with db_sessions() as db:
            # 按本次执行的 session_id 精确过滤，不能取「最后一条」——
            # 其它测试也在写 skill 来源记录，顺序不确定。
            rows = (
                await db.execute(
                    select(SandboxExecution).where(
                        SandboxExecution.source == sandbox_service.SOURCE_SKILL,
                        SandboxExecution.session_id == session_id,
                    )
                )
            ).scalars().all()
            return list(rows)

    rows = asyncio.run(_read())
    assert len(rows) >= 1
    row = rows[-1]
    assert row.source == sandbox_service.SOURCE_SKILL
    assert row.session_id == session_id
    assert row.code.strip() == "print(1)"


@pytest.mark.skipif(not _sandbox_available(), reason="沙盒环境不可用（Docker 未就绪）")
def test_skill_network_run_writes_audit_and_record(db_sessions) -> None:
    """技能脚本走 network 档：租户授权后执行要落一条可筛审计和一条执行记录。

    技能执行器在独立事件循环里跑，审计与记录都用 NullPool 会话工厂，
    这里在用例自己的循环里回读，验证跨循环的写入没有丢失。
    """

    session_id = f"sess-skill-audit-{uuid.uuid4().hex[:8]}"
    original = asyncio.run(_set_network_enabled(True))
    try:
        executor = SandboxCodeExecutor()
        result = executor.execute_code(
            _invocation_context(session_id), _code_input("print('net-audit')")
        )
        assert result.exit_code == 0
        assert "net-audit" in result.stdout

        async def _read() -> tuple[SandboxExecution, list[AuditLog]]:
            async with db_sessions() as db:
                row = (
                    await db.execute(
                        select(SandboxExecution).where(
                            SandboxExecution.source == sandbox_service.SOURCE_SKILL,
                            SandboxExecution.session_id == session_id,
                        )
                    )
                ).scalars().first()
                assert row is not None, "技能执行记录没有落库（跨事件循环写入丢失）"
                audits = (
                    await db.execute(
                        select(AuditLog).where(
                            AuditLog.action == "sandbox.network_run",
                            AuditLog.resource_id == row.id,
                        )
                    )
                ).scalars().all()
                return row, list(audits)

        row, audits = asyncio.run(_read())
        assert row.network_enabled is True, "network 档未把联网状态记进执行记录"
        assert len(audits) == 1, "联网档没有落一条 sandbox.network_run 审计"
        detail = json.loads(audits[0].detail_json)
        assert detail["profile"] == sandbox_service.PROFILE_NETWORK
        assert detail["source"] == sandbox_service.SOURCE_SKILL
    finally:
        if original is None:
            asyncio.run(_set_network_enabled(None))
        else:
            asyncio.run(_set_network_enabled(original == "true"))


def test_sandbox_unavailable_never_falls_back_to_host() -> None:
    """沙盒不可用时必须明确失败，不能退回宿主机执行。

    退回宿主机等于把这套隔离整个作废，所以这里要断言「失败」，
    而不是断言「还能跑出结果」。
    """

    executor = SandboxCodeExecutor()
    with patch.object(
        sandbox_service,
        "run_code",
        side_effect=sandbox_service.SandboxUnavailable("Docker 未就绪"),
    ):
        result = executor.execute_code(
            _invocation_context(), _code_input("print('should not run')")
        )
    assert result.exit_code == 1
    assert "沙盒环境不可用" in result.stderr
    assert "should not run" not in result.stdout
