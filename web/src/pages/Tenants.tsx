import { useAssistantPage } from '@/lib/assistantPage';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Building2, Plus, RefreshCw, UserPlus, UserX } from 'lucide-react';
import {
  Button,
  Chip,
  COL,
  EmptyStateCard,
  ErrorBanner,
  Input,
  Label,
  PageHeader,
  RowAction,
  RowActionIcon,
  StatusPill,
  TableCard,
  TableHead,
  tableLayout,
} from '@/components/ui';
import { Hint } from '@/components/ui/Tooltip';
import { Select } from '@/components/ui/Select';
import { Modal } from '@/components/Modal';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import {
  addTenantMember,
  createTenant,
  listTenantMembers,
  listTenants,
  removeTenantMember,
  updateTenant,
  type Tenant,
  type TenantMember,
  type TenantStatus,
} from '@/api/tenants';
import { useI18n } from '@/i18n/locale';
import { useMe } from '@/store/me';
import { useAuth } from '@/store/auth';
import { errorText } from '@/lib/errors';

// 租户管理：平台管理员建租户、改状态、维护成员。普通用户不可进入。
// 与用户管理同款服务端分页/确认弹窗口径；切换当前租户在侧栏完成。

const SLUG_PATTERN = /^[a-z0-9][a-z0-9_-]*$/;

export default function TenantsPage() {
  const { tr } = useI18n();
  const { me, refresh: refreshMe } = useMe();
  const currentTenantId = useAuth((s) => s.tenantId);
  const setTenant = useAuth((s) => s.setTenant);
  const [items, setItems] = useState<Tenant[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);

  const [formOpen, setFormOpen] = useState(false);
  const [formBusy, setFormBusy] = useState(false);
  const [formErr, setFormErr] = useState<string | null>(null);
  const [editing, setEditing] = useState<Tenant | null>(null);
  const [name, setName] = useState('');
  const [slug, setSlug] = useState('');
  const [status, setStatus] = useState<TenantStatus>('active');

  const [memberTarget, setMemberTarget] = useState<Tenant | null>(null);
  const [members, setMembers] = useState<TenantMember[]>([]);
  const [membersLoading, setMembersLoading] = useState(false);
  const [membersErr, setMembersErr] = useState<string | null>(null);
  const [memberFormOpen, setMemberFormOpen] = useState(false);
  const [memberBusy, setMemberBusy] = useState(false);
  const [memberErr, setMemberErr] = useState<string | null>(null);
  const [memberEmail, setMemberEmail] = useState('');
  const [memberName, setMemberName] = useState('');
  const [memberPassword, setMemberPassword] = useState('');
  const [memberRole, setMemberRole] = useState<'admin' | 'developer' | 'viewer'>('developer');
  const [removeTarget, setRemoveTarget] = useState<TenantMember | null>(null);

  // 与 usePermissions 口径一致：/me 失败时仍认登录 JWT 携带的平台管理员标志，
  // 真实平台管理员不会被锁在门外。
  const authIsPlatformAdmin = useAuth((s) => s.isPlatformAdmin);
  const isPlatformAdmin = me?.is_platform_admin === true || authIsPlatformAdmin;

  const load = useCallback(async (silent = false) => {
    if (silent) setRefreshing(true);
    else setLoading(true);
    try {
      setItems(await listTenants());
      setErr(null);
    } catch (e) {
      setErr(errorText(e));
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    if (!isPlatformAdmin) return;
    void load();
  }, [isPlatformAdmin, load]);

  useAssistantPage('租户管理', 'Tenants', { count: items.length, loading });

  const openCreate = () => {
    setEditing(null);
    setName('');
    setSlug('');
    setStatus('active');
    setFormErr(null);
    setFormOpen(true);
  };

  const openEdit = (tenant: Tenant) => {
    setEditing(tenant);
    setName(tenant.name);
    setSlug(tenant.slug);
    setStatus(tenant.status);
    setFormErr(null);
    setFormOpen(true);
  };

  const submitForm = async () => {
    if (name.trim() === '') {
      setFormErr(tr('租户名称不能为空', 'Tenant name is required'));
      return;
    }
    if (slug.trim() === '') {
      setFormErr(tr('标识不能为空', 'Slug is required'));
      return;
    }
    if (!SLUG_PATTERN.test(slug.trim())) {
      setFormErr(tr('标识只能用小写字母、数字、连字符和下划线，且以字母或数字开头', 'Slug allows lowercase letters, digits, hyphens and underscores, starting with a letter or digit'));
      return;
    }
    setFormBusy(true);
    setFormErr(null);
    try {
      const body = { name: name.trim(), slug: slug.trim(), status };
      if (editing) await updateTenant(editing.id, body);
      else await createTenant(body);
      setFormOpen(false);
      await load(true);
      if (editing) await refreshMe();
    } catch (e) {
      setFormErr(errorText(e));
    } finally {
      setFormBusy(false);
    }
  };

  const toggleStatus = async (tenant: Tenant) => {
    const next: TenantStatus = tenant.status === 'active' ? 'disabled' : 'active';
    setBusyId(tenant.id);
    try {
      await updateTenant(tenant.id, { name: tenant.name, slug: tenant.slug, status: next });
      setErr(null);
      await load(true);
      await refreshMe();
    } catch (e) {
      setErr(errorText(e));
    } finally {
      setBusyId(null);
    }
  };

  // 切换当前租户：写回持久化的 auth.tenantId（后续请求带 X-Tenant-Id），
  // 重拉 /me 刷新当前租户口径；列表本身不需要重新拉取。
  const switchTenant = async (tenant: Tenant) => {
    if (tenant.id === currentTenantId) return;
    if (tenant.status !== 'active') {
      setErr(tr('已停用的租户不能切换', 'Disabled tenants cannot be switched to'));
      return;
    }
    setTenant(tenant.id);
    setErr(null);
    await refreshMe();
  };

  // 成员弹窗请求序号：连续打开不同租户时只接受最后一次响应，
  // 慢的旧响应不得覆盖新租户成员列表；关闭弹窗也递增序号使在途响应作废。
  const membersReqSeq = useRef(0);

  const openMembers = async (tenant: Tenant) => {
    const current = ++membersReqSeq.current;
    setMemberTarget(tenant);
    setMembers([]);
    setMembersErr(null);
    setMembersLoading(true);
    try {
      const list = await listTenantMembers(tenant.id);
      if (current !== membersReqSeq.current) return;
      setMembers(list);
    } catch (e) {
      if (current !== membersReqSeq.current) return;
      setMembersErr(errorText(e));
    } finally {
      if (current === membersReqSeq.current) setMembersLoading(false);
    }
  };

  const closeMembers = useCallback(() => {
    membersReqSeq.current += 1;
    setMemberTarget(null);
  }, []);

  useEffect(() => () => { membersReqSeq.current += 1; }, []);

  const openMemberForm = () => {
    setMemberEmail('');
    setMemberName('');
    setMemberPassword('');
    setMemberRole('developer');
    setMemberErr(null);
    setMemberFormOpen(true);
  };

  const submitMember = async () => {
    if (memberTarget === null) return;
    if (memberEmail.trim() === '') {
      setMemberErr(tr('邮箱不能为空', 'Email is required'));
      return;
    }
    if (memberPassword === '') {
      setMemberErr(tr('初始密码不能为空', 'Initial password is required'));
      return;
    }
    setMemberBusy(true);
    setMemberErr(null);
    try {
      await addTenantMember(memberTarget.id, {
        email: memberEmail.trim(),
        display_name: memberName.trim(),
        password: memberPassword,
        role: memberRole,
      });
      setMemberFormOpen(false);
      setMembers(await listTenantMembers(memberTarget.id));
      await load(true);
    } catch (e) {
      setMemberErr(errorText(e));
    } finally {
      setMemberBusy(false);
    }
  };

  const confirmRemoveMember = async () => {
    if (memberTarget === null || removeTarget === null) return;
    setBusyId(removeTarget.id);
    try {
      await removeTenantMember(memberTarget.id, removeTarget.id);
      setMembers(await listTenantMembers(memberTarget.id));
      await load(true);
    } catch (e) {
      setMembersErr(errorText(e));
    } finally {
      setRemoveTarget(null);
      setBusyId(null);
    }
  };

  if (!isPlatformAdmin) {
    return (
      <main className="anim-fade flex flex-1 flex-col overflow-hidden">
        <PageHeader title={tr('租户管理', 'Tenants')} subtitle={tr('租户与成员', 'Tenants and members')} />
        <div className="flex-1 overflow-y-auto px-6 py-6">
          <div className="mx-auto max-w-3xl">
            <EmptyStateCard
              icon={Building2}
              title={tr('需要平台管理员权限', 'Platform admin required')}
              hint={tr('租户管理只对平台管理员开放。', 'Tenant management is platform-admin only.')}
            />
          </div>
        </div>
      </main>
    );
  }

  return (
    <main className="anim-fade flex flex-1 flex-col overflow-hidden">
      <PageHeader
        title={tr('租户管理', 'Tenants')}
        subtitle={tr('新建租户、启停与成员管理', 'Create tenants, toggle status and manage members')}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="primary" size="sm" type="button" onClick={openCreate}>
              <Plus size={12} />
              {tr('新建租户', 'New tenant')}
            </Button>
            <RowAction
              icon={RefreshCw}
              iconClassName={refreshing ? 'animate-spin' : undefined}
              disabled={loading || refreshing}
              onClick={() => void load(true)}
            >
              {tr('刷新', 'Refresh')}
            </RowAction>
          </div>
        }
      />

      <div className="flex min-h-0 flex-1 flex-col overflow-hidden px-6 py-4">
        {err && <ErrorBanner>{err}</ErrorBanner>}
        {loading ? (
          <div className="flex h-40 items-center justify-center text-[11px] text-zinc-500">
            {tr('加载中…', 'Loading…')}
          </div>
        ) : items.length === 0 ? (
          <EmptyStateCard
            icon={Building2}
            title={tr('还没有租户', 'No tenants yet')}
            hint={tr('点击「新建租户」创建第一个租户。', 'Click "New tenant" to create one.')}
          />
        ) : (
          <TableCard className="min-h-0 flex-1">
            <table {...tableLayout(60)}>
              <colgroup>
                <col className={COL.main} />
                <col className={COL.tag} />
                <col className={COL.tag} />
                <col className={COL.tag} />
                <col className={COL.actions} />
              </colgroup>
              <TableHead>
                <tr className="whitespace-nowrap">
                  <th scope="col" className="px-3 py-2 text-left font-medium">{tr('租户名称', 'Name')}</th>
                  <th scope="col" className="px-3 py-2 text-left font-medium">{tr('标识', 'Slug')}</th>
                  <th scope="col" className="px-3 py-2 text-left font-medium">{tr('成员数', 'Members')}</th>
                  <th scope="col" className="px-3 py-2 text-left font-medium">{tr('状态', 'Status')}</th>
                  <th scope="col" className="px-3 py-2 text-right font-medium">{tr('操作', 'Actions')}</th>
                </tr>
              </TableHead>
              <tbody className="divide-y divide-zinc-800/40">
                {items.map((tenant) => {
                  const busy = busyId === tenant.id;
                  const isCurrent = tenant.id === currentTenantId;
                  return (
                    <tr key={tenant.id} className="transition-colors hover:bg-zinc-900/40">
                      <td className="min-w-0 px-3 py-2">
                        <span className="block truncate text-[12.5px] text-zinc-100" title={tenant.name}>
                          {tenant.name}
                        </span>
                        {isCurrent && (
                          <Chip dense tone="accent">{tr('当前', 'Current')}</Chip>
                        )}
                      </td>
                      <td className="min-w-0 px-3 py-2">
                        <span className="block truncate font-mono text-[11px] text-zinc-400">{tenant.slug}</span>
                      </td>
                      <td className="px-3 py-2 text-[12px] tabular-nums text-zinc-300">
                        {tenant.user_count ?? 0}
                      </td>
                      <td className="px-3 py-2">
                        <StatusPill
                          tone={tenant.status === 'active' ? 'ok' : 'neutral'}
                          label={tenant.status === 'active' ? tr('启用', 'Active') : tr('已停用', 'Disabled')}
                        />
                      </td>
                      <td className="px-3 py-2">
                        <div className="flex items-center justify-end gap-1.5">
                          <Hint
                            content={
                              isCurrent
                                ? tr('当前租户', 'Current tenant')
                                : tenant.status !== 'active'
                                  ? tr('已停用的租户不能切换', 'Disabled tenants cannot be switched to')
                                  : tr('切换到此租户', 'Switch to this tenant')
                            }
                          >
                            <RowAction
                              icon={RefreshCw}
                              disabled={busy || isCurrent || tenant.status !== 'active'}
                              onClick={() => void switchTenant(tenant)}
                            >
                              {isCurrent ? tr('当前', 'Current') : tr('切换', 'Switch')}
                            </RowAction>
                          </Hint>
                          <RowAction icon={UserPlus} disabled={busy} onClick={() => void openMembers(tenant)}>
                            {tr('成员', 'Members')}
                          </RowAction>
                          <RowAction icon={Building2} disabled={busy} onClick={() => openEdit(tenant)}>
                            {tr('编辑', 'Edit')}
                          </RowAction>
                          <RowAction
                            icon={tenant.status === 'active' ? UserX : RefreshCw}
                            tone={tenant.status === 'active' ? 'danger' : 'positive'}
                            disabled={busy || isCurrent}
                            onClick={() => void toggleStatus(tenant)}
                          >
                            {tenant.status === 'active' ? tr('停用', 'Disable') : tr('启用', 'Enable')}
                          </RowAction>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </TableCard>
        )}
      </div>

      {/* 新建 / 编辑租户 */}
      <Modal
        open={formOpen}
        onClose={() => { if (!formBusy) setFormOpen(false); }}
        title={editing ? tr('编辑租户', 'Edit tenant') : tr('新建租户', 'New tenant')}
        footer={
          <>
            <Button variant="ghost" size="sm" type="button" disabled={formBusy} onClick={() => setFormOpen(false)}>
              {tr('取消', 'Cancel')}
            </Button>
            <Button variant="primary" size="sm" type="button" disabled={formBusy} onClick={() => void submitForm()}>
              {formBusy ? tr('保存中…', 'Saving…') : tr('保存', 'Save')}
            </Button>
          </>
        }
      >
        <div className="space-y-3">
          {formErr && <ErrorBanner>{formErr}</ErrorBanner>}
          <div className="space-y-1.5">
            <Label htmlFor="tenant-name">{tr('租户名称', 'Tenant name')}</Label>
            <Input id="tenant-name" value={name} onChange={(e) => setName(e.target.value)} autoFocus />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="tenant-slug">{tr('标识', 'Slug')}</Label>
            <Input
              id="tenant-slug"
              value={slug}
              onChange={(e) => setSlug(e.target.value)}
              disabled={editing !== null}
              placeholder="acme"
            />
            <p className="text-[11px] text-zinc-500">
              {tr('创建后不可修改；小写字母、数字、连字符、下划线。', 'Immutable after creation; lowercase letters, digits, hyphens, underscores.')}
            </p>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="tenant-status">{tr('状态', 'Status')}</Label>
            <Select
              aria-label={tr('状态', 'Status')}
              value={status}
              onValueChange={(v) => setStatus(v as TenantStatus)}
              options={[
                { value: 'active', label: tr('启用', 'Active') },
                { value: 'disabled', label: tr('已停用', 'Disabled') },
              ]}
            />
          </div>
        </div>
      </Modal>

      {/* 成员管理 */}
      <Modal
        open={memberTarget !== null}
        onClose={() => { if (!memberBusy) closeMembers(); }}
        title={tr('租户成员', 'Tenant members')}
        footer={
          <Button variant="ghost" size="sm" type="button" onClick={closeMembers}>
            {tr('关闭', 'Close')}
          </Button>
        }
      >
        <div className="space-y-3">
          <div className="flex items-center justify-between">
            <p className="text-[12px] text-zinc-400">
              {tr(`租户：${memberTarget?.name ?? ''}`, `Tenant: ${memberTarget?.name ?? ''}`)}
            </p>
            <Button variant="primary" size="sm" type="button" onClick={openMemberForm}>
              <Plus size={12} />
              {tr('添加成员', 'Add member')}
            </Button>
          </div>
          {membersErr && <ErrorBanner>{membersErr}</ErrorBanner>}
          {membersLoading ? (
            <div className="py-6 text-center text-[11px] text-zinc-500">{tr('加载中…', 'Loading…')}</div>
          ) : members.length === 0 ? (
            <div className="py-6 text-center text-[11px] text-zinc-500">{tr('暂无成员', 'No members')}</div>
          ) : (
            <div className="max-h-72 space-y-1 overflow-y-auto">
              {members.map((m) => (
                <div key={m.id} className="flex items-center gap-2 rounded-md px-2 py-1.5 hover:bg-zinc-800/40">
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-[12px] text-zinc-200">{m.display_name}</div>
                    <div className="truncate text-[11px] text-zinc-500">{m.email}</div>
                  </div>
                  <Chip dense>{m.role}</Chip>
                  <StatusPill tone={m.status === 'active' ? 'ok' : 'neutral'} label={m.status === 'active' ? tr('启用', 'Active') : tr('停用', 'Disabled')} />
                  <Hint content={tr('移除成员', 'Remove member')}>
                    <RowActionIcon
                      icon={UserX}
                      label={tr('移除成员', 'Remove member')}
                      tone="danger"
                      disabled={busyId === m.id}
                      onClick={() => setRemoveTarget(m)}
                    />
                  </Hint>
                </div>
              ))}
            </div>
          )}
        </div>
      </Modal>

      {/* 添加成员 */}
      <Modal
        open={memberFormOpen}
        onClose={() => { if (!memberBusy) setMemberFormOpen(false); }}
        title={tr('添加成员', 'Add member')}
        footer={
          <>
            <Button variant="ghost" size="sm" type="button" disabled={memberBusy} onClick={() => setMemberFormOpen(false)}>
              {tr('取消', 'Cancel')}
            </Button>
            <Button variant="primary" size="sm" type="button" disabled={memberBusy} onClick={() => void submitMember()}>
              {memberBusy ? tr('添加中…', 'Adding…') : tr('添加', 'Add')}
            </Button>
          </>
        }
      >
        <div className="space-y-3">
          {memberErr && <ErrorBanner>{memberErr}</ErrorBanner>}
          <div className="space-y-1.5">
            <Label htmlFor="member-email">{tr('邮箱', 'Email')}</Label>
            <Input id="member-email" type="email" value={memberEmail} onChange={(e) => setMemberEmail(e.target.value)} autoFocus />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="member-name">{tr('显示名', 'Display name')}</Label>
            <Input id="member-name" value={memberName} onChange={(e) => setMemberName(e.target.value)} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="member-password">{tr('初始密码', 'Initial password')}</Label>
            <Input id="member-password" type="password" value={memberPassword} onChange={(e) => setMemberPassword(e.target.value)} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="member-role">{tr('角色', 'Role')}</Label>
            <Select
              aria-label={tr('角色', 'Role')}
              value={memberRole}
              onValueChange={(v) => setMemberRole(v as 'admin' | 'developer' | 'viewer')}
              options={[
                { value: 'admin', label: tr('管理员', 'Admin') },
                { value: 'developer', label: tr('开发者', 'Developer') },
                { value: 'viewer', label: tr('只读', 'Viewer') },
              ]}
            />
          </div>
        </div>
      </Modal>

      <ConfirmDialog
        open={removeTarget !== null}
        title={tr('移除成员', 'Remove member')}
        description={
          <p>
            {tr('确定移除成员 ', 'Remove member ')}
            <span className="font-sans text-zinc-100">{removeTarget?.email ?? ''}</span>
            {tr('？该账号将被停用，历史数据保留。', '? The account will be disabled; historical data is kept.')}
          </p>
        }
        onConfirm={confirmRemoveMember}
        onClose={() => setRemoveTarget(null)}
      />
    </main>
  );
}
