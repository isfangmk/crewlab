// tenants.ts — 租户管理 API 封装（仅平台管理员可调用）。
import { request } from './client';

export type TenantStatus = 'active' | 'disabled';

// Tenant — 后端 TenantOut，user_count 仅在列表接口返回。
export type Tenant = {
  id: number;
  name: string;
  slug: string;
  status: TenantStatus;
  user_count?: number;
};

export type TenantInput = {
  name: string;
  slug: string;
  status: TenantStatus;
};

export type TenantMember = {
  id: number;
  email: string;
  display_name: string;
  role: 'admin' | 'developer' | 'viewer';
  status: 'active' | 'disabled';
};

export type TenantMemberInput = {
  email: string;
  display_name: string;
  password: string;
  role: 'admin' | 'developer' | 'viewer';
};

export function listTenants(): Promise<Tenant[]> {
  return request<Tenant[]>('GET', '/tenants');
}

export function createTenant(body: TenantInput): Promise<Tenant> {
  return request<Tenant>('POST', '/tenants', body);
}

export function updateTenant(id: number, body: TenantInput): Promise<Tenant> {
  return request<Tenant>('PATCH', `/tenants/${id}`, body);
}

export function listTenantMembers(id: number): Promise<TenantMember[]> {
  return request<TenantMember[]>('GET', `/tenants/${id}/members`);
}

export function addTenantMember(id: number, body: TenantMemberInput): Promise<TenantMember> {
  return request<TenantMember>('POST', `/tenants/${id}/members`, body);
}

export function removeTenantMember(id: number, userId: number): Promise<{ ok: boolean }> {
  return request<{ ok: boolean }>('DELETE', `/tenants/${id}/members/${userId}`);
}
