"""代码解释器工具：沙盒执行 + Artifact 落库。"""

from __future__ import annotations

import json
import uuid

import pytest

from app.adk_runtime.workflow_node_impl import SANDBOX_RESULT_MARKER, parse_envelope
from app.db import SessionLocal
from app.models.sandbox import SandboxExecution
from app.tools.code_interpreter import (
    MAX_ARTIFACT_BYTES,
    MAX_ARTIFACTS,
    _build_chat_script,
    remember_pending,
    run_python,
    take_pending,
    validate_artifacts,
)


def test_build_chat_script_contains_code_and_marker() -> None:
    script = _build_chat_script("print('hi')")
    assert "print('hi')" in script
    assert SANDBOX_RESULT_MARKER in script
    # emit 助手与图表结构构建器在脚本里预置
    assert "emit_chart" in script and "emit_file" in script and "emit_mermaid" in script
    assert "build_chart_option" in script and "def chart(" in script


def test_parse_chat_payload_takes_last_envelope() -> None:
    stdout = "用户 print 的内容\n" + SANDBOX_RESULT_MARKER + '{"artifacts": [], "error": ""}'
    payload = parse_envelope(stdout, label="解释器")
    assert payload["error"] == ""
    with pytest.raises(RuntimeError, match="结果信封"):
        parse_envelope("没有任何信封", label="解释器")


async def test_run_python_executes_and_collects_chart() -> None:
    """沙盒（local 执行器）跑代码：print 回传、图表产出结构正确。"""

    code = (
        "print('开始计算')\n"
        "result = {'total': 1 + 2}\n"
        "emit_chart({'xAxis': {'type': 'category', 'data': ['a', 'b']},"
        " 'yAxis': {'type': 'value'}, 'series': [{'type': 'bar', 'data': [1, 2]}]}, '示例图')\n"
        "emit_table({'columns': ['项', '值'], 'rows': [['total', 3]]}, '汇总')\n"
        "print('结束', result['total'])\n"
    )
    result = await run_python(code, purpose="图表产出验证", tool_context=None)
    assert result["status"] == "succeeded", result["error"]
    assert "开始计算" in result["stdout_tail"] and "结束 3" in result["stdout_tail"]
    assert result["error"] == ""
    # 无 tool_context（手动运行口径）：payload 直接进返回值
    assert result["artifacts"][0]["kind"] == "chart"
    assert result["artifacts"][0]["payload"]["series"][0]["data"] == [1, 2]
    assert result["artifacts"][1]["kind"] == "table"


async def test_run_python_emit_mermaid_artifact() -> None:
    """emit_mermaid 产出 kind=mermaid 的图定义产出物，payload 是源码字符串。"""

    code = (
        "emit_mermaid('flowchart TD\\n  A[开始] --> B{判断}\\n  B -->|是| C[完成]', '审批流程')\n"
    )
    result = await run_python(code, purpose="mermaid 产出验证", tool_context=None)
    assert result["status"] == "succeeded", result["error"]
    artifact = result["artifacts"][0]
    assert artifact["kind"] == "mermaid"
    assert artifact["title"] == "审批流程"
    assert artifact["mime"] == "text/plain"
    assert "flowchart TD" in artifact["payload"]
    assert "A[开始] --> B{判断}" in artifact["payload"]


async def test_run_python_chart_helper_builds_structure() -> None:
    """chart() 助手在沙盒里产出图表产出物：结构映射跑通，不进输出 token。"""

    code = (
        "option = chart({'x': ['一', '二'], 'series': [{'name': '销量', 'data': [3, 5]}]},"
        " 'line', '月度销量')\n"
        "print(option['series'][0]['type'])\n"
    )
    result = await run_python(code, purpose="chart 助手验证", tool_context=None)
    assert result["status"] == "succeeded", result["error"]
    artifact = result["artifacts"][0]
    assert artifact["kind"] == "chart"
    assert artifact["title"] == "月度销量"
    assert artifact["payload"]["series"][0]["type"] == "line"
    assert artifact["payload"]["series"][0]["data"] == [3, 5]
    # 结构零配色：颜色由前端主题注入
    assert '"color"' not in json.dumps(artifact["payload"], ensure_ascii=False)


async def test_run_python_file_artifact_bytes_roundtrip() -> None:
    """emit_file 的 base64 在落库侧还原为原始字节。"""

    import base64

    raw = "列A,列B\n1,2\n".encode("utf-8")
    code = (
        f"emit_file('result.csv', '{base64.b64encode(raw).decode()}', 'text/csv')\n"
    )
    result = await run_python(code, tool_context=None)
    assert result["status"] == "succeeded"
    decoded = base64.b64decode(result["artifacts"][0]["payload"]["data"])
    assert decoded == raw


async def test_run_python_error_returns_traceback() -> None:
    """用户代码抛异常：error 带回 traceback，status=failed，沙盒仍留执行记录。"""

    code = "raise ValueError('故意失败')"
    result = await run_python(code, tool_context=None)
    assert result["status"] == "failed"
    assert "ValueError" in result["error"] and "故意失败" in result["error"]


def test_pending_registry_roundtrip() -> None:
    """暂存区按 tool_call_id 取走并清除；未知 id 返回空。"""

    remember_pending("fc-1", [{"kind": "chart", "payload": {"a": 1}}])
    assert take_pending("fc-1") == [{"kind": "chart", "payload": {"a": 1}}]
    assert take_pending("fc-1") == []


def test_validate_artifacts_rejects_invalid_kind_and_oversize() -> None:
    """产出物类型与体积都要在进内存/落库前显式拒绝。"""

    with pytest.raises(ValueError, match="kind 非法"):
        validate_artifacts([{"kind": "exe", "payload": {}}])
    with pytest.raises(ValueError, match="最多"):
        validate_artifacts([{"kind": "text", "payload": "x"}] * (MAX_ARTIFACTS + 1))
    import base64

    oversize = base64.b64encode(b"x" * (MAX_ARTIFACT_BYTES + 1)).decode()
    with pytest.raises(ValueError, match="体积超限"):
        validate_artifacts(
            [{"kind": "file", "payload": {"name": "big.bin", "data": oversize}}]
        )
    with pytest.raises(ValueError, match="base64"):
        validate_artifacts(
            [{"kind": "file", "payload": {"name": "bad.bin", "data": "!!!"}}]
        )


async def test_run_python_failure_recorded_in_sandbox_executions() -> None:
    """执行记录进 sandbox_executions（source=chat），失败也留痕。"""

    from sqlalchemy import select

    # purpose 会原样写进 source_ref：用它精确捞本用例那条记录，
    # 不受测试租户里历史执行记录累积的影响。
    marker = f"解释器留痕验证-{uuid.uuid4().hex[:8]}"
    result = await run_python("raise ValueError('故意失败')", purpose=marker, tool_context=None)
    assert result["status"] == "failed", result["error"]
    async with SessionLocal() as db:
        row = (
            await db.execute(
                select(SandboxExecution).where(
                    SandboxExecution.source == "chat",
                    SandboxExecution.source_ref == marker,
                )
            )
        ).scalar_one_or_none()
    assert row is not None
    # 落库的是包装后的脚本（含 repr(code)），不是原始代码正文；
    # 用 stdout 里用户代码实际产生的文本确认记录对应本次失败执行。
    assert "故意失败" in row.stdout
