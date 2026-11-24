import { create } from 'zustand';
import { persist, createJSONStorage } from 'zustand/middleware';

export type Session = {
  access_token: string;
  role: string;
  email: string;
  // 默认租户取自行登录后 /me（LoginResponse 不含 tenant 字段）
  tenant_id?: number;
  is_platform_admin?: boolean;
};

export type AuthState = {
  token: string | null;
  email: string | null;
  role: string | null;
  // 当前生效租户：平台管理员切换后写入，作为 X-Tenant-Id 发往后端
  tenantId: number | null;
  isPlatformAdmin: boolean;
  setSession(s: Session): void;
  setTenant(tenantId: number): void;
  logout(): void;
};

export const useAuth = create<AuthState>()(
  persist(
    (set) => ({
      token: null,
      email: null,
      role: null,
      tenantId: null,
      isPlatformAdmin: false,
      setSession: (s) =>
        set({
          token: s.access_token,
          role: s.role,
          email: s.email,
          tenantId: s.tenant_id ?? null,
          isPlatformAdmin: s.is_platform_admin ?? false,
        }),
      // 切换租户：只改当前租户，token 不变（平台管理员可跨租户）
      setTenant: (tenantId) => set({ tenantId }),
      logout: () =>
        set({
          token: null,
          email: null,
          role: null,
          tenantId: null,
          isPlatformAdmin: false,
        }),
    }),
    {
      name: 'ongrid.auth',
      storage: createJSONStorage(() => localStorage),
    }
  )
);

export function getToken(): string | null {
  return useAuth.getState().token;
}

/** 当前生效租户 id；作为 X-Tenant-Id 请求头发出。 */
export function getTenantId(): number | null {
  return useAuth.getState().tenantId;
}
