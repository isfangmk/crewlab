"""沙盒入参校验：不依赖 Docker，纯规则校验。

这些用例覆盖「提交前就能判定」的错误：包名非法、空代码、非法来源/档位、
断网档下要求装依赖。它们必须在起容器之前就失败，否则用户会拿到一个
看着像自己代码写错的执行记录。
"""

from __future__ import annotations

import pytest

from app.services.sandbox import sandbox_service


def _ctx() -> sandbox_service.SandboxContext:
    return sandbox_service.SandboxContext(
        source=sandbox_service.SOURCE_MANUAL, source_ref="test"
    )


async def test_rejects_untrusted_package_names() -> None:
    """包名会进容器里的 pip 命令，shell 元字符与路径穿越必须先挡掉。"""

    for bad in ("requests; rm -rf /", "../../etc/passwd", "a b", "pkg|x"):
        with pytest.raises(ValueError, match="非法的 pip 包名"):
            await sandbox_service.run_code(
                code="print(1)", ctx=_ctx(), libraries=[bad]
            )


async def test_rejects_blank_package_name() -> None:
    with pytest.raises(ValueError, match="不能包含空字符串"):
        await sandbox_service.run_code(code="print(1)", ctx=_ctx(), libraries=["  "])


async def test_rejects_too_many_packages() -> None:
    packages = [f"pkg{i}" for i in range(sandbox_service.MAX_LIBRARIES + 1)]
    with pytest.raises(ValueError, match="最多"):
        await sandbox_service.run_code(code="print(1)", ctx=_ctx(), libraries=packages)


async def test_safe_profile_rejects_libraries_even_when_env_network_enabled() -> None:
    """联网与否只由档位决定：env 开了沙盒联网，safe 档装依赖仍要拦在起容器前。

    这是 profile 改造后的关键回归——旧实现读 env，导致 safe 档也能联网装包。
    """

    from app.config import get_settings

    if get_settings().sandbox_executor != "docker":
        pytest.skip("断网拦截是 docker 执行器的规则，local 执行器直接拒绝装依赖")
    # 默认档就是 safe；即使 .env 里 SANDBOX_NETWORK_ENABLED=true 也必须拒绝。
    with pytest.raises(ValueError, match="未联网"):
        await sandbox_service.run_code(
            code="print(1)", ctx=_ctx(), libraries=["requests==2.31.0"]
        )


async def test_rejects_libraries_with_safe_profile_explicit() -> None:
    """显式传 safe 档装依赖同样要拒绝，口径与默认档一致。"""

    from app.config import get_settings

    if get_settings().sandbox_executor != "docker":
        pytest.skip("断网拦截是 docker 执行器的规则，local 执行器直接拒绝装依赖")
    with pytest.raises(ValueError, match="未联网"):
        await sandbox_service.run_code(
            code="print(1)", ctx=_ctx(), libraries=["requests"],
            profile=sandbox_service.PROFILE_SAFE,
        )


async def test_rejects_empty_code() -> None:
    with pytest.raises(ValueError, match="不能为空"):
        await sandbox_service.run_code(code="   ", ctx=_ctx())


async def test_rejects_invalid_source() -> None:
    """来源必须在白名单内，否则前端按来源枚举渲染会白屏。"""

    bad_ctx = sandbox_service.SandboxContext(source="unknown")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="沙盒来源非法"):
        await sandbox_service.run_code(code="print(1)", ctx=bad_ctx)


async def test_rejects_invalid_profile() -> None:
    """档位必须是 safe/network 之一，非法值要在起容器前挡掉。"""

    with pytest.raises(ValueError, match="沙箱档位非法"):
        await sandbox_service.run_code(
            code="print(1)", ctx=_ctx(), profile="admin"
        )


async def test_rejects_invalid_timeout() -> None:
    """超时超出上限要拒绝，避免一次执行把请求挂死。"""

    with pytest.raises(ValueError, match="沙盒超时非法"):
        await sandbox_service.run_code(
            code="print(1)", ctx=_ctx(),
            timeout_seconds=sandbox_service.MAX_TIMEOUT_SECONDS + 1,
        )
