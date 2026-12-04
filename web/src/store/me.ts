// me.ts — small in-memory cache + hook for /v1/me.
//
// 只缓存当前会话；不持久化到 localStorage（auth token 已经持久了，重登
// 后这里会被组件的 useEffect 重拉一次）。组件用法：
//   const { me, loading, error, refresh } = useMe();
//   if (me?.role !== 'admin') return <EmptyState ... />
import { useCallback, useEffect, useState } from 'react';
import { create } from 'zustand';
import { getMe, type Me } from '@/api/users';
import { useAuth } from '@/store/auth';
import { errorText } from '@/lib/errors';

type MeIdentity = { token: string | null; tenantId: number | null };

type MeStore = {
  me: Me | null;
  loading: boolean;
  error: string | null;
  // 仅记录最新一次请求的在途 promise 及其租户/token 身份。
  inflight: Promise<Me | null> | null;
  inflightIdentity: MeIdentity | null;
  set(me: Me): void;
  clear(): void;
  setLoading(b: boolean): void;
  setError(s: string | null): void;
  setInflight(p: Promise<Me | null> | null, identity: MeIdentity | null): void;
};

// 请求代次：每次真正发出 /me 都递增，旧代次的响应一律丢弃，
// 保证切租户后旧请求不会覆盖新租户的数据。
let requestGeneration = 0;

function currentIdentity(): MeIdentity {
  const { token, tenantId } = useAuth.getState();
  return { token, tenantId };
}

function identityMatches(a: MeIdentity | null, b: MeIdentity): boolean {
  if (a === null) return false;
  return a.token === b.token && a.tenantId === b.tenantId;
}

export const useMeStore = create<MeStore>((set) => ({
  me: null,
  loading: false,
  error: null,
  inflight: null,
  inflightIdentity: null,
  set: (me) => set({ me, error: null }),
  clear: () => {
    // 登出/token 失效：连同代次一起作废，在途请求即使后到也不得写回。
    requestGeneration += 1;
    set({ me: null, error: null, inflight: null, inflightIdentity: null, loading: false });
  },
  setLoading: (b) => set({ loading: b }),
  setError: (s) => set({ error: s }),
  setInflight: (p, identity) => set({ inflight: p, inflightIdentity: identity }),
}));

// loadMe — 同一身份的单飞：多个组件同时挂载只发一次请求。
// force 用于刷新/切租户：必发新请求（不复用旧在途 promise），旧请求按代次
// + 租户/token 身份双重校验丢弃，不会把旧租户的数据写进缓存或 auth。
// 非 force 时同身份在途直接复用，避免重复挂载堆叠请求。
export async function loadMe(force = false): Promise<Me | null> {
  const st = useMeStore.getState();
  if (!force && st.me) return st.me;

  const identity = currentIdentity();
  if (!force && st.inflight && identityMatches(st.inflightIdentity, identity)) return st.inflight;

  const gen = ++requestGeneration;
  const isCurrent = () =>
    gen === requestGeneration && identityMatches(currentIdentity(), identity);

  useMeStore.getState().setLoading(true);
  useMeStore.getState().setError(null);
  const p = getMe()
    .then((m) => {
      // 过期响应不写缓存、不回写 auth：切租户时旧租户的 /me 绝不能污染当前租户。
      if (!isCurrent()) return null;
      useMeStore.getState().set(m);
      // 首次拉取 /me：把后端权威的当前租户与平台管理员标志写回 auth，
      // 后续请求才会带 X-Tenant-Id。平台管理员已在侧栏手动切过时以 auth 的租户值为准。
      const auth = useAuth.getState();
      if (auth.token) {
        if (auth.tenantId === null) auth.setTenant(m.tenant_id);
        if (auth.isPlatformAdmin !== m.is_platform_admin) {
          useAuth.setState({ isPlatformAdmin: m.is_platform_admin });
        }
      }
      return m;
    })
    .catch((e) => {
      if (!isCurrent()) throw e;
      const msg = errorText(e);
      useMeStore.getState().setError(msg);
      throw e;
    })
    .finally(() => {
      // 只有最新代次才收口 loading/inflight，旧请求不得清掉新请求的在途状态。
      if (!isCurrent()) return;
      useMeStore.getState().setLoading(false);
      if (useMeStore.getState().inflight === p) {
        useMeStore.getState().setInflight(null, null);
      }
    });

  useMeStore.getState().setInflight(p, identity);
  try {
    return await p;
  } catch {
    return null;
  }
}

// useMe — hook 接口。token 失效时自动清空，登录后 mount 自动拉一次。
export function useMe() {
  const me = useMeStore((s) => s.me);
  const loading = useMeStore((s) => s.loading);
  const error = useMeStore((s) => s.error);
  const token = useAuth((s) => s.token);
  const [, setTick] = useState(0);

  const refresh = useCallback(async () => {
    await loadMe(true);
    setTick((n) => n + 1);
  }, []);

  useEffect(() => {
    if (!token) {
      useMeStore.getState().clear();
      return;
    }
    if (!me && !loading) {
      void loadMe(false);
    }
  }, [token, me, loading]);

  return { me, loading, error, refresh };
}

// usePermissions — derived flags off `me.role`. Falls back
// to useAuth().role so the very first render after login isn't gated
// off (admin entries would otherwise flicker hidden until /v1/me
// resolves; that flash was reported as "我登录了 admin 但看不到用户
// 管理 / 设置"). useAuth().role comes straight from the JWT login
// response so it's available synchronously on first paint.
export function usePermissions() {
  const { me } = useMe();
  const authRole = useAuth((s) => s.role);
  const role = me?.role ?? authRole;
  return {
    role,
    isAdmin: role === 'admin',
    isDeveloper: role === 'developer',
    isViewer: role === 'viewer',
    // canMutate covers create / modify / delete of own resources +
    // running ClassMutating skills + ack-ing incidents. Excludes viewer.
    canMutate: role === 'admin' || role === 'developer',
  };
}
