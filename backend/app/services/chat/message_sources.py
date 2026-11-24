"""回答引用来源的抽取与归一化（落库器单一收口）。

工具结果在 tool_end 时到达，形状由两个工具契约决定：
- query_knowledge → knowledge_service.search_for_agent：
  items[doc_id,title,path,chunk_index,excerpt,score]
- web_search → deepseek_web_search：
  results[title,url,snippet,summary,date,rerank_score]

抽取结果按首次出现顺序去重，落库到本回合最后一条正文行的 sources_json。
前端只读该字段渲染正文 [n] 角标与文末引用列表，不再从工具卡现算，
也不跨消息猜数据关系。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from urllib.parse import quote

_SEARCH_NAMES = frozenset({"query_knowledge", "web_search"})


def _is_search_tool(name: str) -> bool:
    return name in _SEARCH_NAMES or "search" in name or "knowledge" in name


def _first_string(row: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = row.get(key)
        if isinstance(value, str) and value != "":
            return value
    return ""


def _pick_list(result: Any) -> list[Any]:
    if not isinstance(result, dict):
        return []
    for key in ("items", "results"):
        value = result.get(key)
        if isinstance(value, list):
            return value
    return []


def extract_sources(tool_name: str, result: Any) -> list[dict[str, Any]]:
    """从一次工具结果抽取引用来源；非检索工具或形状不符时返回空列表。"""

    if not _is_search_tool(tool_name):
        return []
    out: list[dict[str, Any]] = []
    for raw in _pick_list(result):
        if not isinstance(raw, dict):
            continue
        title = _first_string(raw, "title")
        if title == "":
            continue

        url = _first_string(raw, "url")
        doc_id = _first_string(raw, "doc_id")
        href = url or (f"/knowledge?doc={quote(doc_id, safe='')}" if doc_id else "")
        kind = "web" if url else ("knowledge" if doc_id else "other")

        item: dict[str, Any] = {"key": "", "kind": kind, "title": title}
        if href:
            item["href"] = href
        path = _first_string(raw, "path")
        if path:
            item["path"] = path
        excerpt = _first_string(raw, "excerpt", "snippet", "summary")
        if excerpt:
            item["excerpt"] = excerpt
        score = raw.get("score")
        if not isinstance(score, (int, float)):
            score = raw.get("rerank_score")
        if isinstance(score, (int, float)):
            item["score"] = score
        chunk_index = raw.get("chunk_index")
        if isinstance(chunk_index, int):
            item["chunkIndex"] = chunk_index
        item["key"] = f"{kind}|{href or title}|{item.get('chunkIndex', '')}"
        out.append(item)
    return out


def collect_sources(calls: Iterable[tuple[str, Any]]) -> list[dict[str, Any]]:
    """合并多条工具结果的来源，按 key 去重并保持首次出现顺序。"""

    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for name, result in calls:
        for item in extract_sources(name, result):
            if item["key"] in seen:
                continue
            seen.add(item["key"])
            out.append(item)
    return out
