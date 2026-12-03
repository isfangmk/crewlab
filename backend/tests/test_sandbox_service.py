"""沙盒服务层行为：脚本协议、记录查询、档位决策与落库。

覆盖范围：
  - 工作流代码节点的沙盒脚本协议：结果信封解析、读取键登记、失败信封；
  - 执行记录查询：来源 / 状态筛选、关键字、服务端分页、概览汇总；
  - 档位：safe/network 决策、租户授权读取、联网审计落库；
  - 执行记录落库：成功与失败都要留下一行。
不覆盖：真实容器里的执行（依赖 Docker 环境；由 test_sandbox_execution.py 覆盖）。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.pool import NullPool

from app.adk_runtime.workflow_node_impl import (
    SANDBOX_RESULT_MARKER,
    _build_sandbox_script,
    _parse_sandbox_reads,
    parse_envelope,
)
from app.db import create_db_engine
from app.models.audit import AuditLog
from app.models.llm import AppSetting
from app.models.sandbox import SandboxExecution
from app.request_context import user_id_var
from app.services.sandbox import sandbox_query_service, sandbox_service


@asynccontextmanager
async def _db_sessions() -> AsyncGenerator[object, None]:
    """用例独立的 sessionmaker。

    模块级 engine 会跨事件循环复用连接池，而每个 async 用例跑在自己的循环里，
    直接用它会在下一次用例里报 Event loop is closed。
    """

    from app.config import get_settings

    engine = create_db_engine(get_settings().database_url)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def _new_id(tag: str, suffix: str) -> str:
    """派生本次用例专属 id，避免跨轮跑固定主键冲突。"""
    return f"exec-{tag}-{suffix}"


# ---------------- 沙盒脚本协议 ----------------


def test_sandbox_script_wraps_state_and_code() -> None:
    """脚本要把状态和节点代码都带进去，否则容器里跑不起来。"""

    script = _build_sandbox_script(
        code="def run(state):\n    return state['a']\n",
        state={"a": 7},
    )
    # 状态以 JSON 形式内联，不能是 Python repr（容器里没有宿主的对象）
    assert json.dumps({"a": 7}, ensure_ascii=False) in script
    assert "def run(state)" in script
    assert SANDBOX_RESULT_MARKER in script


def test_sandbox_script_handles_non_serializable_state() -> None:
    """状态里出现不可 JSON 化的值时不能崩，要能降级成字符串。"""

    class Weird:
        pass

    script = _build_sandbox_script(
        code="def run(state):\n    return 1\n",
        state={"x": Weird()},
    )
    assert "def run(state)" in script


def test_parse_payload_reads_result_and_reads() -> None:
    """结果信封里既有返回值也有读到的键，两者都要取出来。"""

    stdout = (
        "用户代码的普通输出\n"
        f"{SANDBOX_RESULT_MARKER}"
        + json.dumps(
            {"result": {"total": 5}, "reads": {"a": 2, "b": 3}, "error": ""},
            ensure_ascii=False,
        )
        + "\n"
    )
    payload = parse_envelope(stdout, label="沙盒")
    assert payload["result"] == {"total": 5}
    assert _parse_sandbox_reads(stdout) == {"a": 2, "b": 3}


def test_parse_payload_takes_the_last_envelope() -> None:
    """代码自己也可能打印标记行，要取最后那个真正的信封。"""

    stdout = (
        f"{SANDBOX_RESULT_MARKER}{{}}\n"
        f"{SANDBOX_RESULT_MARKER}"
        + json.dumps({"result": 1, "reads": {}, "error": ""})
        + "\n"
    )
    assert parse_envelope(stdout, label="沙盒")["result"] == 1


def test_parse_payload_raises_when_envelope_missing() -> None:
    """没有信封说明脚本没跑到发结果那步，不能当成空结果。"""

    with pytest.raises(RuntimeError, match="沙盒没有返回结果信封"):
        parse_envelope("只有普通输出", label="沙盒")


def test_parse_reads_returns_empty_when_envelope_missing() -> None:
    """取不到信封时读到的键按空处理，失败路径不该因此再抛一次。"""

    assert _parse_sandbox_reads("普通输出") == {}


# ---------------- 执行记录查询 ----------------


async def _make_record(db, **kwargs) -> SandboxExecution:
    """插入一条执行记录；session_id 用用例专属值隔离历史数据。"""

    tag = kwargs.pop("tag", uuid.uuid4().hex[:8])
    defaults = {
        "id": _new_id(tag, "default"),
        "source": "workflow",
        "source_ref": "node1",
        "session_id": f"sandbox-test-{tag}",
        "workflow_run_id": f"run-{tag}",
        "language": "python",
        "image": "python:3.12-slim",
        "network_enabled": False,
        "code": "print(1)",
        "stdout": "1\n",
        "stderr": "",
        "exit_code": 0,
        "status": "succeeded",
        "error": None,
        "duration_ms": 100,
        "started_at": datetime.now(timezone.utc),
    }
    defaults.update(kwargs)
    row = SandboxExecution(**defaults)
    db.add(row)
    await db.commit()
    return row


@pytest.mark.asyncio
async def test_list_filters_by_source_and_status() -> None:
    """来源与状态筛选要真的过滤，而不是把筛选条件忽略掉。"""

    tag = uuid.uuid4().hex[:8]
    async with _db_sessions() as maker:
        async with maker() as db:
            await _make_record(db, tag=tag, id=_new_id(tag, "a"), source="workflow", status="succeeded")
            await _make_record(db, tag=tag, id=_new_id(tag, "b"), source="skill", status="failed")
            await _make_record(db, tag=tag, id=_new_id(tag, "c"), source="chat", status="succeeded")
            rows, total = await sandbox_query_service.list_executions(
                db, source="skill", session_id=f"sandbox-test-{tag}",
                limit=50, offset=0,
            )
            assert total == 1
            assert rows[0].source == "skill"

            rows, total = await sandbox_query_service.list_executions(
                db, source="chat", session_id=f"sandbox-test-{tag}",
                limit=50, offset=0,
            )
            assert total == 1
            assert rows[0].source == "chat"

            rows, total = await sandbox_query_service.list_executions(
                db, status="failed", session_id=f"sandbox-test-{tag}",
                limit=50, offset=0,
            )
            assert total == 1
            assert rows[0].status == "failed"


@pytest.mark.asyncio
async def test_list_rejects_unknown_source_and_status() -> None:
    """非法筛选值要报错，不能静默返回空列表让人以为「没有记录」。"""

    async with _db_sessions() as maker:
        async with maker() as db:
            with pytest.raises(ValueError, match="不支持的 source"):
                await sandbox_query_service.list_executions(db, source="未知来源")
            with pytest.raises(ValueError, match="不支持的 status"):
                await sandbox_query_service.list_executions(db, status="未知状态")


@pytest.mark.asyncio
async def test_list_paginates_with_offset() -> None:
    """分页要真的按 offset 切片，total 是筛选后的总数。"""

    tag = uuid.uuid4().hex[:8]
    async with _db_sessions() as maker:
        async with maker() as db:
            for i in range(3):
                await _make_record(db, tag=tag, id=_new_id(tag, f"page-{i}"), source="manual")
            rows, total = await sandbox_query_service.list_executions(
                db, source="manual", session_id=f"sandbox-test-{tag}",
                limit=2, offset=0,
            )
            assert total == 3
            assert len(rows) == 2

            rows, total = await sandbox_query_service.list_executions(
                db, source="manual", session_id=f"sandbox-test-{tag}",
                limit=2, offset=2,
            )
            assert total == 3
            assert len(rows) == 1


@pytest.mark.asyncio
async def test_list_matches_keyword_across_fields() -> None:
    """关键字要能命中来源标识、代码正文与输出。"""

    tag = uuid.uuid4().hex[:8]
    async with _db_sessions() as maker:
        async with maker() as db:
            await _make_record(db, tag=tag, id=_new_id(tag, "kw"), source_ref=f"节点{tag}", stdout=f"结果{tag}\n")
            rows, total = await sandbox_query_service.list_executions(
                db, q=f"节点{tag}", session_id=f"sandbox-test-{tag}",
                limit=50, offset=0,
            )
            assert total == 1
            assert rows[0].source_ref == f"节点{tag}"

            rows, total = await sandbox_query_service.list_executions(
                db, q=f"结果{tag}", session_id=f"sandbox-test-{tag}",
                limit=50, offset=0,
            )
            assert total == 1


@pytest.mark.asyncio
async def test_list_filters_by_time_window() -> None:
    """started_from / started_to 要按开始时间过滤，边界值包含在内。"""

    tag = uuid.uuid4().hex[:8]
    base = datetime.now(timezone.utc) - timedelta(days=1)
    async with _db_sessions() as maker:
        async with maker() as db:
            await _make_record(db, tag=tag, id=_new_id(tag, "old"), started_at=base)
            await _make_record(db, tag=tag, id=_new_id(tag, "new"), started_at=base + timedelta(hours=2))
            window_from = base + timedelta(hours=1)
            window_to = base + timedelta(hours=3)
            rows, total = await sandbox_query_service.list_executions(
                db, session_id=f"sandbox-test-{tag}",
                started_from=window_from, started_to=window_to,
                limit=50, offset=0,
            )
            assert total == 1
            assert rows[0].id == _new_id(tag, "new")


@pytest.mark.asyncio
async def test_summary_counts_by_source_and_status() -> None:
    """概览要能按来源与状态给出数量，并且与本次写入的数据一致。"""

    tag = uuid.uuid4().hex[:8]
    async with _db_sessions() as maker:
        async with maker() as db:
            before = await sandbox_query_service.summarize(db)
            await _make_record(db, tag=tag, id=_new_id(tag, "s1"), source="skill", status="succeeded")
            await _make_record(db, tag=tag, id=_new_id(tag, "s2"), source="skill", status="failed")
            summary = await sandbox_query_service.summarize(db)
            # 只断言增量，不依赖全局总数；分组计数必须包含本次写入。
            assert summary["total"] == before["total"] + 2
            assert summary["by_source"].get("skill", 0) >= before["by_source"].get("skill", 0) + 2
            assert summary["by_status"].get("succeeded", 0) >= before["by_status"].get("succeeded", 0) + 1
            assert summary["by_status"].get("failed", 0) >= before["by_status"].get("failed", 0) + 1
            assert summary["avg_duration_ms"] >= 0


# ---------------- 档位决策与审计 ----------------


@pytest.mark.asyncio
async def test_tenant_allows_network_reads_setting() -> None:
    """租户联网授权从 AppSetting 读，缺省 fail-closed。"""

    from app.config import get_settings

    engine = create_db_engine(get_settings().database_url, poolclass=NullPool)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            original = await db.scalar(
                select(AppSetting).where(AppSetting.key == "sandbox.network_enabled")
            )
            original_value = original.value if original else None
            try:
                if original is None:
                    db.add(AppSetting(key="sandbox.network_enabled", value="true"))
                else:
                    original.value = "true"
                await db.commit()
                assert await sandbox_service._tenant_allows_network() is True

                row = await db.scalar(
                    select(AppSetting).where(AppSetting.key == "sandbox.network_enabled")
                )
                row.value = "false"
                await db.commit()
                assert await sandbox_service._tenant_allows_network() is False

                await db.delete(row)
                await db.commit()
                assert await sandbox_service._tenant_allows_network() is False  # 缺配置 fail-closed
            finally:
                if original_value is None:
                    leftover = await db.scalar(
                        select(AppSetting).where(AppSetting.key == "sandbox.network_enabled")
                    )
                    if leftover is not None:
                        await db.delete(leftover)
                else:
                    restored = await db.scalar(
                        select(AppSetting).where(AppSetting.key == "sandbox.network_enabled")
                    )
                    if restored is None:
                        db.add(AppSetting(key="sandbox.network_enabled", value=original_value))
                    else:
                        restored.value = original_value
                await db.commit()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_log_profile_decision_writes_audit_for_network() -> None:
    """联网档决策要落一条 sandbox.network_run 审计，带 uid / profile / source。

    用 NullPool 会话工厂写审计，等价于技能执行器跨事件循环的场景：
    在用例自己的循环里回读，验证写入没有丢。
    """

    execution_id = f"exec-profile-{uuid.uuid4().hex[:8]}"
    uid_token = user_id_var.set("90000001")
    try:
        ctx = sandbox_service.SandboxContext(
            source=sandbox_service.SOURCE_SKILL, source_ref="audit-skill"
        )
        await sandbox_service._log_profile_decision(
            execution_id, sandbox_service.PROFILE_NETWORK, ctx,
            network_enabled=True, executor="docker", image="python:3.12-slim",
        )

        async with _db_sessions() as maker:
            async with maker() as db:
                audits = (
                    await db.execute(
                        select(AuditLog).where(
                            AuditLog.action == "sandbox.network_run",
                            AuditLog.resource_id == execution_id,
                        )
                    )
                ).scalars().all()
        assert len(audits) == 1
        detail = json.loads(audits[0].detail_json)
        assert detail["profile"] == sandbox_service.PROFILE_NETWORK
        assert detail["source"] == sandbox_service.SOURCE_SKILL
        assert detail["source_ref"] == "audit-skill"
        assert detail["uid"] == "90000001"
        assert audits[0].actor_user_id == 90000001
    finally:
        user_id_var.reset(uid_token)


@pytest.mark.asyncio
async def test_log_profile_decision_safe_writes_no_audit() -> None:
    """safe 档（断网）不写联网审计，避免告警噪声。"""

    execution_id = f"exec-profile-{uuid.uuid4().hex[:8]}"
    ctx = sandbox_service.SandboxContext(source=sandbox_service.SOURCE_WORKFLOW, source_ref="n1")
    await sandbox_service._log_profile_decision(
        execution_id, sandbox_service.PROFILE_SAFE, ctx,
        network_enabled=False, executor="docker", image="python:3.12-slim",
    )
    async with _db_sessions() as maker:
        async with maker() as db:
            audits = (
                await db.execute(
                    select(AuditLog).where(
                        AuditLog.action == "sandbox.network_run",
                        AuditLog.resource_id == execution_id,
                    )
                )
            ).scalars().all()
    assert audits == []


# ---------------- 落库 ----------------


@pytest.mark.asyncio
async def test_record_is_written_with_source_context() -> None:
    """每次执行都要留一行，带上来源、代码、输出与耗时。"""

    execution_id = f"exec-write-{uuid.uuid4().hex[:8]}"
    async with _db_sessions() as maker:
        async with maker() as db:
            await sandbox_service._record(
                execution_id=execution_id,
                ctx=sandbox_service.SandboxContext(
                    source=sandbox_service.SOURCE_SKILL,
                    source_ref="sample-skill",
                    session_id="sess-9",
                ),
                image="python:3.12-slim",
                network_enabled=True,
                code="print('hi')",
                stdout="hi\n",
                stderr="",
                exit_code=0,
                status="succeeded",
                error="",
                duration_ms=42,
                started_at=datetime.now(timezone.utc),
            )
            row = await db.get(SandboxExecution, execution_id)
            assert row is not None
            assert row.source == "skill"
            assert row.source_ref == "sample-skill"
            assert row.session_id == "sess-9"
            assert row.stdout == "hi\n"
            assert row.exit_code == 0
            assert row.status == "succeeded"
            assert row.duration_ms == 42
            assert row.image == "python:3.12-slim"
            assert row.network_enabled is True


def test_truncate_marks_cut_text() -> None:
    """超长正文要截断并标注原长度，让人知道这不是全部。"""

    text = "x" * 100
    out = sandbox_service._truncate(text, 10)
    assert out.startswith("x" * 10)
    assert "已截断" in out
    assert "100" in out
    # 没超长时原样返回
    assert sandbox_service._truncate("short", 10) == "short"


def test_execution_to_wire_exposes_contract() -> None:
    """对外字段要齐：来源、代码、输出、退出码、状态、耗时。"""

    row = SandboxExecution(
        id="e1",
        source="workflow",
        source_ref="n1",
        session_id="",
        workflow_run_id="r1",
        language="python",
        image="img",
        network_enabled=False,
        code="c",
        stdout="o",
        stderr="",
        exit_code=1,
        status="failed",
        error="boom",
        duration_ms=7,
    )
    wire = sandbox_service.execution_to_wire(row)
    for key in (
        "id",
        "source",
        "source_ref",
        "code",
        "stdout",
        "stderr",
        "exit_code",
        "status",
        "error",
        "duration_ms",
        "network_enabled",
        "started_at",
        "finished_at",
    ):
        assert key in wire
    assert wire["status"] == "failed"
    assert wire["exit_code"] == 1
