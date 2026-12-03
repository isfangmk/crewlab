"""知识库上传原件：字节直接随文档行入库，删除后随行清理。"""

from __future__ import annotations

import urllib.parse
import uuid

import httpx
import pytest

from tests.conftest import login_access_token


@pytest.mark.asyncio
async def test_upload_source_stored_in_db_and_delete_cleans(
    env: dict[str, str], api_base: str
) -> None:
    """上传 → 下载字节一致（来自 DB）→ 删除文档后原件随行消失。"""

    async with httpx.AsyncClient(base_url=api_base, timeout=120.0) as client:
        if (await client.get("/healthz")).status_code != 200:
            pytest.skip("后端未就绪")
        token = await login_access_token(client, env)
        headers = {"Authorization": f"Bearer {token}"}

        raw = f"原件入库验证 {uuid.uuid4().hex[:8]}：字节随文档行存 PG。".encode("utf-8")
        filename = "原件入库验证.txt"
        up = await client.post(
            "/api/v1/knowledge/upload",
            headers=headers,
            files={"file": (filename, raw, "text/plain")},
            data={"path": "原件入库验证", "title": "原件入库验证"},
        )
        if up.status_code == 503:
            pytest.skip(f"嵌入服务不可用: {up.text}")
        assert up.status_code == 200, up.text
        doc = up.json()

        try:
            # 下载接口返回的字节来自文档行，与上传原件一致
            dl = await client.get(f"/api/v1/knowledge/docs/{doc['id']}/source", headers=headers)
            assert dl.status_code == 200, dl.text
            assert dl.content == raw
            disposition = urllib.parse.unquote(dl.headers.get("content-disposition", ""))
            assert filename in disposition
            # service_bytes 元数据仍与原件一致
            got = await client.get(f"/api/v1/knowledge/docs/{doc['id']}", headers=headers)
            assert got.json()["source_bytes"] == len(raw)
        finally:
            deleted = await client.delete(f"/api/v1/knowledge/docs/{doc['id']}", headers=headers)
            assert deleted.status_code == 200, deleted.text

        # 删除后原件随文档行一起消失，再下载显式 404
        dl = await client.get(f"/api/v1/knowledge/docs/{doc['id']}/source", headers=headers)
        assert dl.status_code == 404


@pytest.mark.asyncio
async def test_download_source_404_for_missing_doc(env: dict[str, str], api_base: str) -> None:
    """下载接口对不存在的文档显式 404，不做静默降级。"""

    async with httpx.AsyncClient(base_url=api_base, timeout=60.0) as client:
        if (await client.get("/healthz")).status_code != 200:
            pytest.skip("后端未就绪")
        token = await login_access_token(client, env)
        headers = {"Authorization": f"Bearer {token}"}
        resp = await client.get("/api/v1/knowledge/docs/not-exist-doc/source", headers=headers)
        assert resp.status_code == 404


@pytest.mark.asyncio
async def test_download_source_404_for_manual_doc(env: dict[str, str], api_base: str) -> None:
    """手工新建的文档没有原件，下载显式 404。"""

    async with httpx.AsyncClient(base_url=api_base, timeout=120.0) as client:
        if (await client.get("/healthz")).status_code != 200:
            pytest.skip("后端未就绪")
        token = await login_access_token(client, env)
        headers = {"Authorization": f"Bearer {token}"}
        marker = f"无原件{uuid.uuid4().hex[:8]}"
        created = await client.post(
            "/api/v1/knowledge/docs",
            headers=headers,
            json={"title": marker, "content": f"{marker} 正文"},
        )
        if created.status_code == 503:
            pytest.skip(f"嵌入服务不可用: {created.text}")
        assert created.status_code == 200, created.text
        doc = created.json()
        try:
            resp = await client.get(f"/api/v1/knowledge/docs/{doc['id']}/source", headers=headers)
            assert resp.status_code == 404
        finally:
            await client.delete(f"/api/v1/knowledge/docs/{doc['id']}", headers=headers)
