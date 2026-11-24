"""运行时覆盖率采集单例：由 coverage 启动器注册，API 路由读取快照。

普通模式启动时无人注册，snapshot() 返回 None，路由据此告知前端「未启用」。
历史累计通过 slipcover 官方 merge_coverage 在读取时并进当前快照，使重启
后覆盖率接着累计；不在插桩实例内部注入状态，避免路径归一化不一致。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_sci: Any | None = None
_source_root: Path | None = None
_history_cov: dict | None = None
_history_path: str = ""


def _canonical(path: str) -> str:
    """与 slipcover.merge_coverage 一致地 resolve 到绝对路径再比较。

    coverage.json 的 key 是相对 cwd 的（app\\x.py），而 all_seen 的 key 是
    co.co_filename（绝对路径），必须 resolve 后才能跨两者匹配。
    """

    try:
        return str(Path(path).resolve())
    except OSError:
        return path


def set_instrumenter(sci: Any, source_root: str, history_path: str = "") -> None:
    """coverage 启动器在起 uvicorn 前注册采集器（单一来源）。"""

    global _sci, _source_root, _history_cov, _history_path
    _sci = sci
    _source_root = Path(source_root)
    _history_path = history_path
    _history_cov = None
    if history_path and Path(history_path).is_file():
        try:
            history = json.loads(Path(history_path).read_text(encoding="utf-8"))
            if history.get("meta", {}).get("software") == "slipcover":
                _history_cov = history
                logger.info("覆盖率历史已载入 path=%s covered=%s", history_path, history["summary"]["covered_lines"])
            else:
                logger.warning("覆盖率历史格式不符，忽略 path=%s", history_path)
        except (OSError, json.JSONDecodeError, KeyError):
            logger.warning("覆盖率历史读取失败，忽略 path=%s", history_path, exc_info=True)
    logger.info("运行时覆盖率采集已启用 source=%s", source_root)


def _merged_snapshot() -> dict:
    """当前快照与历史累计的并集（历史行只要曾执行过即算覆盖）。"""

    import slipcover as sc

    current = _sci.get_coverage()
    if _history_cov is None:
        return current
    # merge_coverage 会原地修改 a，必须深拷贝历史避免多次读取后状态漂移
    merged = json.loads(json.dumps(_history_cov))
    return sc.merge_coverage(merged, current)


def snapshot() -> dict | None:
    """当前覆盖率快照（含历史累计）；未启用返回 None。"""

    if _sci is None:
        return None
    return _merged_snapshot()


def file_detail(path: str) -> dict | None:
    """单文件逐行明细：行号 + 源码（仅返回已覆盖/未覆盖的行）。"""

    if _sci is None or _source_root is None:
        return None
    cov = _merged_snapshot()
    key = next(
        (k for k in cov["files"] if k.replace("\\", "/") == path.replace("\\", "/")),
        None,
    )
    if key is None:
        return None
    entry = cov["files"][key]
    wanted = set(entry["executed_lines"]) | set(entry["missing_lines"])
    source: dict[str, str] = {}
    # key 形如 app\services\chat\x.py，source_root 已指向 backend/app，去掉前缀避免重复一层
    rel = key.replace("\\", "/").removeprefix("app/")
    src_path = _source_root / rel
    if src_path.is_file():
        lines = src_path.read_text(encoding="utf-8", errors="replace").splitlines()
        for n in wanted:
            if 1 <= n <= len(lines):
                source[str(n)] = lines[n - 1]
    return {
        "path": key,
        "executed_lines": entry["executed_lines"],
        "missing_lines": entry["missing_lines"],
        "source": source,
    }


def reset_file(path: str) -> bool:
    """清空单文件的累计覆盖：内存已执行行 + 历史基线同时清，返回是否命中。"""

    if _sci is None or _source_root is None:
        return False
    target = _canonical(path)
    cov = _merged_snapshot()
    key = next((k for k in cov["files"] if _canonical(k) == target), None)
    if key is None:
        return False

    # 1) 内存：清掉当前进程已采集的该文件行，否则下次快照又把它们算回覆盖。
    with _sci.lock:
        seen_key = next((k for k in _sci.all_seen if _canonical(k) == target), None)
        if seen_key is not None:
            _sci.all_seen.pop(seen_key, None)

    # 2) 历史基线：删掉该文件条目并写回，避免重启后从文件恢复。
    if _history_cov is not None:
        for k in [k for k in _history_cov["files"] if _canonical(k) == target]:
            _history_cov["files"].pop(k, None)
        from slipcover.slipcover import add_summaries

        add_summaries(_history_cov)
        if _history_path:
            Path(_history_path).write_text(
                json.dumps(_history_cov, ensure_ascii=False), encoding="utf-8"
            )

    logger.info("覆盖率累计已重置 file=%s", key)
    return True


def merge_and_save(history_path: str) -> None:
    """把当前（含历史）累计快照写回历史文件，作为下次启动的基线。"""

    if _sci is None:
        return
    merged = _merged_snapshot()
    path = Path(history_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(merged, ensure_ascii=False), encoding="utf-8")
    logger.info("覆盖率累计已写回 path=%s covered=%s", history_path, merged["summary"]["covered_lines"])
