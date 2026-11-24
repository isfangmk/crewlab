"""runtime_coverage.reset_file 定向测试：真 Slipcover 实例，验证清内存 + 清历史两处。"""

from __future__ import annotations

import json
from pathlib import Path

import slipcover as sc


def test_reset_file_clears_memory_and_history(tmp_path: Path) -> None:
    from app.services import runtime_coverage as rc

    source_dir = tmp_path / "app"
    source_dir.mkdir()
    # 真实可编译的源码文件，slipcover 才能插桩出 code_lines
    target = source_dir / "target.py"
    target.write_text("def hit(x):\n    return x + 1\n", encoding="utf-8")

    history_path = tmp_path / "coverage.json"
    # history key 用相对形式（模拟真实 coverage.json），需能 resolve 到 target 的绝对路径。
    # 测试里用 os.path.relpath 生成相对 tmp_path 的表示，保证 resolve 回到同一文件。
    import os

    rel_key = os.path.relpath(target, Path.cwd()).replace("/", "\\")
    history = json.loads(
        json.dumps(
            {
                "meta": {"software": "slipcover", "version": "1.1.0", "branch_coverage": False},
                "files": {
                    rel_key: {"executed_lines": [1, 2], "missing_lines": []},
                },
            }
        )
    )
    from slipcover.slipcover import add_summaries

    add_summaries(history)
    history_path.write_text(json.dumps(history), encoding="utf-8")

    sci = sc.Slipcover(source=[str(source_dir)])
    rc.set_instrumenter(sci, str(source_dir), str(history_path))

    # 内存里也放一份该文件的已执行行，模拟当前进程已采集
    sci.all_seen[str(target)] = {1, 2}

    # 重置前：目标文件在快照里算覆盖
    before = rc.snapshot()
    assert any("target.py" in k for k in before["files"])

    # 重置目标文件：传相对 key（与前端拿到的 coverage.json key 一致）
    assert rc.reset_file(rel_key) is True

    # 1) 内存已清：all_seen 不再有该文件
    assert not any("target.py" in k for k in sci.all_seen)

    # 2) 历史已清：目标条目从基线删除，且已写回磁盘
    persisted = json.loads(history_path.read_text(encoding="utf-8"))
    assert all("target.py" not in k for k in persisted["files"])

    # 重置后快照：目标文件已不在合并结果里（code_lines 仍需该文件存在才列出）
    after = rc.snapshot()
    target_keys = [k for k in after["files"] if "target.py" in k]
    if target_keys:
        # 若 slipcover 仍列出该文件，其 executed_lines 必为空（历史与内存都没了）
        assert all(not after["files"][k]["executed_lines"] for k in target_keys)
