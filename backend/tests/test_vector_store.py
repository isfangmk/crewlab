"""向量存储抽象层：工厂分支。"""

from __future__ import annotations

import pytest

from app.config import get_settings
from app.vector_store import (
    KNOWLEDGE_NAMESPACE,
    MCP_TOOL_NAMESPACE,
    MEMORY_NAMESPACE,
    VectorStoreUnavailable,
    build_vector_store,
    raise_vector_store_unavailable,
)
from app.vector_store.pgvector_backend import from_pg_vector, to_pg_vector


def test_reserved_namespaces_are_distinct() -> None:
    """知识库/工具/记忆三类向量 namespace 必须互不重叠，避免互相污染。"""

    assert len({KNOWLEDGE_NAMESPACE, MCP_TOOL_NAMESPACE, MEMORY_NAMESPACE}) == 3


def test_to_pg_vector_literal() -> None:
    """pgvector 文本字面量保持浮点精度标记。"""

    assert to_pg_vector([1.0, 0.5]) == "[1.0,0.5]"


def test_from_pg_vector() -> None:
    """pgvector 列值还原：文本字面量与 list/tuple 两种驱动形态都要支持。"""

    expected = [-0.00010538101, 0.0546875, 1.0]
    literal = to_pg_vector(expected)
    assert from_pg_vector(literal) == pytest.approx(expected)
    assert from_pg_vector(expected) == pytest.approx(expected)
    assert from_pg_vector(tuple(expected)) == pytest.approx(expected)


def test_build_vector_store_branches(monkeypatch) -> None:
    """验证各分支：auto 推导 / none / 非法值 / 协议守卫。

    get_settings 是 lru_cache：每次改环境变量后都必须 cache_clear，
    否则读到的还是上一分支的缓存配置。
    """

    from app.vector_store.pgvector_backend import PgVectorStore

    monkeypatch.setenv("VECTOR_BACKEND", "pgvector")
    monkeypatch.setenv("DATABASE_URL", "mysql://x/y")
    get_settings.cache_clear()
    try:
        # pgvector 要求 PG 业务库：配错即显式失败
        with pytest.raises(ValueError, match="postgresql"):
            build_vector_store()

        monkeypatch.setenv("VECTOR_BACKEND", "none")
        get_settings.cache_clear()
        assert build_vector_store() is None

        monkeypatch.setenv("VECTOR_BACKEND", "非法值")
        get_settings.cache_clear()
        with pytest.raises(ValueError, match="取值无效"):
            build_vector_store()

        monkeypatch.setenv("VECTOR_BACKEND", "auto")
        monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://aiwb:aiwb@127.0.0.1:1/db")
        get_settings.cache_clear()
        assert isinstance(build_vector_store(), PgVectorStore)

        with pytest.raises(VectorStoreUnavailable):
            raise_vector_store_unavailable()
    finally:
        # monkeypatch 恢复环境变量后必须清缓存，否则后续用例读到污染配置
        get_settings.cache_clear()
