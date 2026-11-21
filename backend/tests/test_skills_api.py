"""用户技能：CRUD + zip 导入导出往返（真实后端 + 真实 PG）。"""

from __future__ import annotations

import base64
import io
import uuid
import zipfile

import httpx
import pytest

from tests.conftest import login_access_token

# 1x1 PNG：验证二进制资源走 base64 往返不失真
_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _payload(key: str) -> dict:
    return {
        "key": key,
        "description": "集成测试用技能：解释慢查询并给出索引建议。",
        "instructions": "# 慢查询\n\n1. 先读 references/checks.md\n2. 再按 scripts/plan.sh 采集执行计划",
        "preapproved_tools": "",
        "risk": "safe",
        "group": "other",
        "tools": ["query_knowledge"],
        "inject_state": True,
        "references": [{"path": "checks.md", "text": "# 检查清单\n\n- 执行计划\n"}],
        "assets": [{"path": "logo.png", "base64": base64.b64encode(_PNG_BYTES).decode("ascii")}],
        "scripts": [{"path": "plan.sh", "text": "#!/bin/sh\necho explain\n"}],
    }


def _skill_zip(skill_md: str, extra: dict[str, str] | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("SKILL.md", skill_md)
        for path, content in (extra or {}).items():
            zf.writestr(path, content)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_skill_crud_and_zip_roundtrip(env: dict[str, str], api_base: str) -> None:
    key = f"it-skill-{uuid.uuid4().hex[:8]}"
    async with httpx.AsyncClient(base_url=api_base, timeout=60.0) as client:
        if (await client.get("/healthz")).status_code != 200:
            pytest.skip("后端未就绪")
        token = await login_access_token(client, env)
        headers = {"Authorization": f"Bearer {token}"}

        created = await client.post("/api/v1/skills", headers=headers, json=_payload(key))
        assert created.status_code == 200, created.text
        assert created.json()["source"] == "user"
        # 平台内新建的技能来源标记为 created
        assert created.json()["origin"] == "created"

        # 详情带资源正文，编辑回填不丢文件
        detail = await client.get(f"/api/v1/skills/{key}", headers=headers)
        assert detail.status_code == 200, detail.text
        body = detail.json()
        # 工具能力已收口到助理层，详情不再回吐 tools；保留现行契约断言
        assert body["inject_state"] is True
        assert body["references"][0]["path"] == "checks.md"
        assert "执行计划" in body["references"][0]["text"]
        assert base64.b64decode(body["assets"][0]["base64"]) == _PNG_BYTES
        assert body["scripts"][0]["text"].startswith("#!/bin/sh")

        # 重名创建必须显式失败，不能静默覆盖
        dup = await client.post("/api/v1/skills", headers=headers, json=_payload(key))
        assert dup.status_code == 400, dup.text

        updated = dict(_payload(key))
        updated["instructions"] = "# 慢查询\n\n按时间线记录后再给索引建议。"
        patched = await client.patch(f"/api/v1/skills/{key}", headers=headers, json=updated)
        assert patched.status_code == 200, patched.text
        assert "按时间线记录" in patched.json()["instructions"]

        # 导出：ADK 目录结构 + 平台侧 metadata 原样往返
        exported = await client.get(f"/api/v1/skills/{key}/export", headers=headers)
        assert exported.status_code == 200, exported.text
        with zipfile.ZipFile(io.BytesIO(exported.content)) as zf:
            names = set(zf.namelist())
            assert {"SKILL.md", "references/checks.md", "assets/logo.png", "scripts/plan.sh"} <= names
            skill_md = zf.read("SKILL.md").decode("utf-8")
        assert f"name: {key}" in skill_md
        assert "risk: safe" in skill_md
        assert "group: other" in skill_md

        # 导出的包能再解析（预览不写库）
        parsed = await client.post(
            "/api/v1/skills/parse",
            headers=headers,
            files={"file": ("skill.zip", exported.content, "application/zip")},
        )
        assert parsed.status_code == 200, parsed.text
        preview = parsed.json()
        assert preview["key"] == key
        assert preview["risk"] == "safe"
        assert preview["group"] == "other"
        assert [f["path"] for f in preview["scripts"]] == ["plan.sh"]

        deleted = await client.delete(f"/api/v1/skills/{key}", headers=headers)
        assert deleted.status_code == 200, deleted.text
        gone = await client.get(f"/api/v1/skills/{key}", headers=headers)
        assert gone.status_code == 404


@pytest.mark.asyncio
async def test_skill_import_zip(env: dict[str, str], api_base: str) -> None:
    key = f"it-import-{uuid.uuid4().hex[:8]}"
    skill_md = f"""---
name: {key}
description: 从 zip 导入的技能
---

# 导入正文

读 references/guide.md。
"""
    raw = _skill_zip(skill_md, {"references/guide.md": "# 指南\n\n一步一步来。\n"})

    async with httpx.AsyncClient(base_url=api_base, timeout=60.0) as client:
        if (await client.get("/healthz")).status_code != 200:
            pytest.skip("后端未就绪")
        token = await login_access_token(client, env)
        headers = {"Authorization": f"Bearer {token}"}

        # 包内没有 risk/group 时必须显式给出
        missing = await client.post(
            "/api/v1/skills/import",
            headers=headers,
            files={"file": ("skill.zip", raw, "application/zip")},
        )
        assert missing.status_code == 400, missing.text
        assert "风险等级" in missing.text

        imported = await client.post(
            "/api/v1/skills/import",
            headers=headers,
            files={"file": ("skill.zip", raw, "application/zip")},
            data={"risk": "safe", "group": "other"},
        )
        assert imported.status_code == 200, imported.text
        body = imported.json()
        assert body["key"] == key
        assert body["class"] == "safe"
        assert body["group"] == "other"
        assert body["references"][0]["path"] == "guide.md"
        # zip 导入的技能来源标记为 imported，与平台内新建区分
        assert body["origin"] == "imported"

        await client.delete(f"/api/v1/skills/{key}", headers=headers)


@pytest.mark.asyncio
async def test_skill_import_rejects_zip_slip(env: dict[str, str], api_base: str) -> None:
    key = f"it-slip-{uuid.uuid4().hex[:8]}"
    skill_md = f"---\nname: {key}\ndescription: 路径穿越样例\n---\n\n正文\n"
    raw = _skill_zip(skill_md, {"../escaped.txt": "should not land"})

    async with httpx.AsyncClient(base_url=api_base, timeout=60.0) as client:
        if (await client.get("/healthz")).status_code != 200:
            pytest.skip("后端未就绪")
        token = await login_access_token(client, env)
        headers = {"Authorization": f"Bearer {token}"}
        resp = await client.post(
            "/api/v1/skills/parse",
            headers=headers,
            files={"file": ("skill.zip", raw, "application/zip")},
        )
        assert resp.status_code == 400, resp.text


@pytest.mark.asyncio
async def test_skill_declares_mcp_tool(env: dict[str, str], api_base: str) -> None:
    """工具能力已收口到助理层：技能载荷里的旧 tools 字段被忽略，目录不回吐工具能力。"""

    key = f"it-mcp-skill-{uuid.uuid4().hex[:8]}"
    async with httpx.AsyncClient(base_url=api_base, timeout=60.0) as client:
        if (await client.get("/healthz")).status_code != 200:
            pytest.skip("后端未就绪")
        token = await login_access_token(client, env)
        headers = {"Authorization": f"Bearer {token}"}

        payload = _payload(key)
        # 旧契约字段：能力收口后应被忽略，不再自动授予任何工具
        payload["tools"] = ["mcp__some_server__some_tool"]
        created = await client.post("/api/v1/skills", headers=headers, json=payload)
        assert created.status_code == 200, created.text
        try:
            summary = next(
                item
                for item in (await client.get("/api/v1/skills", headers=headers)).json()["items"]
                if item["key"] == key
            )
            # 目录项按现行契约返回技能属性，不再含工具能力字段
            assert summary["key"] == key
            assert summary["class"] == "safe"
            assert summary["inject_state"] is True
            assert "tools" not in summary
        finally:
            await client.delete(f"/api/v1/skills/{key}", headers=headers)
