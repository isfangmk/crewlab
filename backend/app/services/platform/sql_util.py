"""SQL 片段的公共安全工具：LIKE 通配符转义等。

集中一处是为了安全口径统一：用户输入的 % / _ / \\ 若不转义会让 LIKE 变成
全表匹配（越权读取），任何调用点都不许自己再写一份。
"""

from __future__ import annotations


def escape_like(value: str) -> str:
    """转义 LIKE 通配符；调用方在 ilike/likes 时还需传 escape="\\\\"。"""

    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
