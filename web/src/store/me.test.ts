// /me 加载竞态测试：force 必须重发请求，切租户时旧租户响应不得污染缓存。
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { loadMe, useMeStore } from './me';
import { useAuth } from '@/store/auth';
import type { Me } from '@/api/users';

// getMe 由 loadMe 通过模块导入调用，这里用 vi.mock 替换成可延迟的假请求。
const { getMeMock } = vi.hoisted(() => ({ getMeMock: vi.fn() }));
vi.mock('@/api/users', () => ({ getMe: getMeMock }));

function makeMe(tenantId: number, id = 1): Me {
  return {
    id,
    email: `u${id}@x.com`,
    display_name: `U${id}`,
    phone: '',
    role: 'admin',
    status: 'active',
    memberships: [],
    tenant_id: tenantId,
    home_tenant_id: tenantId,
    is_platform_admin: false,
    current_tenant: null,
    tenants: [],
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => { resolve = r; });
  return { promise, resolve };
}

describe('loadMe', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    useMeStore.getState().clear();
    useAuth.setState({ token: 'tok', tenantId: 10, isPlatformAdmin: false });
  });

  it('非 force 同身份在途请求复用，不重复发起', async () => {
    const d = deferred<Me>();
    getMeMock.mockReturnValue(d.promise);

    const a = loadMe(false);
    const b = loadMe(false);
    expect(getMeMock).toHaveBeenCalledTimes(1);

    d.resolve(makeMe(10));
    await Promise.all([a, b]);
  });

  it('force 即使在途也重发请求，并用最新响应覆盖缓存', async () => {
    const first = deferred<Me>();
    const second = deferred<Me>();
    getMeMock.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);

    const a = loadMe(false);
    const b = loadMe(true); // force：必须发第二个请求
    expect(getMeMock).toHaveBeenCalledTimes(2);

    first.resolve(makeMe(10, 1));
    await a;
    second.resolve(makeMe(10, 2));
    await b;

    expect(useMeStore.getState().me?.id).toBe(2);
  });

  it('切租户后旧租户的慢响应不得覆盖新租户缓存', async () => {
    const oldReq = deferred<Me>();
    const newReq = deferred<Me>();
    getMeMock.mockReturnValueOnce(oldReq.promise).mockReturnValueOnce(newReq.promise);

    // 旧租户 10 的 /me 在途
    const old = loadMe(true);
    // 切到租户 20：身份变化，必发新请求
    useAuth.setState({ tenantId: 20 });
    const fresh = loadMe(true);

    // 旧响应后到，必须被丢弃
    oldReq.resolve(makeMe(10, 1));
    await old;
    expect(useMeStore.getState().me).toBeNull();

    newReq.resolve(makeMe(20, 2));
    await fresh;
    expect(useMeStore.getState().me?.tenant_id).toBe(20);
    expect(useMeStore.getState().me?.id).toBe(2);
  });
});
