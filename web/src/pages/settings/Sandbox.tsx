import { useAssistantPage } from '@/lib/assistantPage';
import { ErrorBanner, Button, Label, SectionCard } from '@/components/ui';
import { Select } from '@/components/ui/Select';
import { useCallback, useEffect, useState } from 'react';
import { Loader2, Save } from 'lucide-react';
import { listSettings, setSetting } from '@/api/settings';
import { useI18n } from '@/i18n/locale';
import { errorText } from '@/lib/errors';
import { useAuth } from '@/store/auth';

// 沙箱档位策略：仅一个租户级开关，决定本租户是否允许联网档。
const CATEGORY = 'sandbox';
const NETWORK_KEY = 'network_enabled';

export default function SettingsSandbox() {
  const { tr } = useI18n();
  // 该配置是租户级：切换租户必须重新加载，且要防止旧租户的慢响应覆盖新值。
  const tenantId = useAuth((s) => s.tenantId);
  const [networkEnabled, setNetworkEnabled] = useState<'true' | 'false'>('false');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    void listSettings(CATEGORY)
      .then((res) => {
        if (cancelled) return;
        const row = res.items.find((i) => i.key === NETWORK_KEY);
        setNetworkEnabled(row?.value === 'true' ? 'true' : 'false');
        setErr(null);
      })
      .catch((e) => { if (!cancelled) setErr(errorText(e)); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [tenantId]);

  const onSave = useCallback(async () => {
    setSaving(true);
    setErr(null);
    try {
      await setSetting(CATEGORY, NETWORK_KEY, networkEnabled);
    } catch (e) {
      setErr(errorText(e));
    } finally {
      setSaving(false);
    }
  }, [networkEnabled]);

  if (loading) {
    return <div className="flex items-center gap-2 px-6 py-10 text-[12px] text-zinc-500"><Loader2 size={14} className="animate-spin" />{tr('加载中…', 'Loading…')}</div>;
  }

  return (
    <div className="flex flex-col gap-4">
      {err !== null && <ErrorBanner>{err}</ErrorBanner>}
      <SectionCard
        title={tr('沙箱档位授权', 'Sandbox profile authorization')}
        description={tr('控制本租户是否允许联网沙箱档；安全档始终可用。', 'Control whether this tenant allows the network sandbox profile; the safe profile is always available.')}
      >
        <div className="flex flex-col gap-2">
          <Label htmlFor="sandbox-network">{tr('联网沙箱档', 'Network sandbox profile')}</Label>
          <Select
            aria-label={tr('联网沙箱档', 'Network sandbox profile')}
            value={networkEnabled}
            onValueChange={(next) => setNetworkEnabled(next as 'true' | 'false')}
            options={[
              { value: 'false', label: tr('禁止（默认，仅安全档）', 'Disabled (default, safe only)') },
              { value: 'true', label: tr('允许（可联网、装依赖、下载执行二进制）', 'Enabled (network, pip installs, download & run binaries)') },
            ]}
          />
          <p className="text-[11px] leading-4 text-zinc-500">
            {tr(
              '开启后，工作流代码节点可显式选择联网档；联网档每次执行都会留下审计与告警日志。对话解释器始终锁死安全档，不受此开关影响。',
              'When enabled, workflow code nodes can explicitly select the network profile; every network run leaves an audit and warning log. The chat interpreter is always locked to the safe profile regardless of this setting.',
            )}
          </p>
        </div>
      </SectionCard>
      <div className="flex justify-end">
        <Button variant="primary" size="sm" onClick={() => void onSave()} disabled={saving}>
          {saving ? <Loader2 size={12} className="animate-spin" /> : <Save size={12} />}
          {tr('保存', 'Save')}
        </Button>
      </div>
    </div>
  );
}
