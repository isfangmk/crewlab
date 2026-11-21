// 助理人设编辑：模板 + 系统提示 + 关键提醒 + 输出格式。
//
// 这几块在运行时由 compose_persona 拼进人设；编辑时一并给出，避免只填了正文
// 却以为关键提醒与输出格式也会生效。
import { Button, Label, Select, Textarea } from '@/components/ui';
import { useI18n } from '@/i18n/locale';
import type { OutputFormat } from '@/api/agents';
import { OUTPUT_FORMATS } from '@/api/agents';
import { PERSONA_TEMPLATES, type PersonaTemplate } from '@/lib/personaTemplates';

export type PersonaValue = {
  systemPrompt: string;
  criticalReminder: string;
  outputFormat: OutputFormat;
};

export const OUTPUT_FORMAT_LABELS: Record<OutputFormat, { zh: string; en: string; hint: { zh: string; en: string } }> = {
  free: {
    zh: '自由文本',
    en: 'Free text',
    hint: { zh: '不额外约束格式', en: 'No extra format constraint' },
  },
  json: {
    zh: 'JSON 对象',
    en: 'JSON object',
    hint: { zh: '只输出一个 JSON 对象，不加代码块与解释', en: 'One JSON object, no code fence or commentary' },
  },
  checklist: {
    zh: '清单',
    en: 'Checklist',
    hint: { zh: 'Markdown 清单，每行一条可执行结论', en: 'Markdown checklist, one actionable item per line' },
  },
};

export function PersonaFields({
  value,
  onChange,
  error,
}: {
  value: PersonaValue;
  onChange: (patch: Partial<PersonaValue>) => void;
  error?: string | null;
}) {
  const { tr } = useI18n();

  const applyTemplate = (tpl: PersonaTemplate) => {
    onChange({
      systemPrompt: tpl.prompt,
      criticalReminder: tpl.criticalReminder,
      outputFormat: tpl.outputFormat,
    });
  };

  return (
    <div className="space-y-4">
      <div>
        <div className="mb-1 text-[11px] font-medium uppercase tracking-wide text-zinc-400">
          {tr('人设模板', 'Persona template')}
        </div>
        <div className="flex flex-wrap gap-1.5">
          {PERSONA_TEMPLATES.map((tpl) => (
            <Button
              key={tpl.id}
              type="button"
              variant="outline"
              size="sm"
              className="px-2 py-0.5 text-[11px]"
              onClick={() => applyTemplate(tpl)}
            >
              {tr(tpl.zh, tpl.en)}
            </Button>
          ))}
        </div>
        <div className="mt-1 text-[11px] text-zinc-500">
          {tr(
            '套用模板会同时覆盖正文、关键提醒与输出格式。',
            'Applying a template overwrites the prompt, reminder and output format.',
          )}
        </div>
      </div>

      <div>
        <div className="mb-1 text-[11px] font-medium uppercase tracking-wide text-zinc-400">
          {tr('系统提示', 'System prompt')} <span className="text-danger">*</span>
        </div>
        <Textarea
          value={value.systemPrompt}
          onChange={(e) => onChange({ systemPrompt: e.target.value })}
          placeholder={tr(
            '你是 X 专家，遇到 Y 类问题先做 Z...',
            'You are an X expert; when seeing a Y problem, first do Z...',
          )}
          className="h-32 w-full resize-y"
        />
      </div>

      <div>
        <Label className="block">
          <div className="mb-1 text-[11px] font-medium uppercase tracking-wide text-zinc-400">
            {tr('关键提醒', 'Critical reminder')}
          </div>
          <Textarea
            value={value.criticalReminder}
            onChange={(e) => onChange({ criticalReminder: e.target.value })}
            placeholder={tr(
              '写进「必须遵守」段落：禁止臆测、写操作先给影响面等',
              'Injected under "Must follow": no guessing, state impact before writes, etc.',
            )}
            className="h-20 w-full resize-y"
          />
        </Label>
        <div className="mt-1 text-[11px] text-zinc-500">
          {tr(
            '运行时拼在系统提示之后，优先级高于正文。',
            'Appended after the prompt at runtime, with higher priority.',
          )}
        </div>
      </div>

      <div>
        <Label className="block">
          <div className="mb-1 text-[11px] font-medium uppercase tracking-wide text-zinc-400">
            {tr('输出格式', 'Output format')}
          </div>
          <Select
            label={tr('输出格式', 'Output format')}
            value={value.outputFormat}
            onValueChange={(v) => onChange({ outputFormat: v as OutputFormat })}
            className="w-full"
          >
            {OUTPUT_FORMATS.map((fmt) => (
              <option key={fmt} value={fmt}>
                {tr(OUTPUT_FORMAT_LABELS[fmt].zh, OUTPUT_FORMAT_LABELS[fmt].en)}
              </option>
            ))}
          </Select>
        </Label>
        <div className="mt-1 text-[11px] text-zinc-500">
          {tr(
            OUTPUT_FORMAT_LABELS[value.outputFormat].hint.zh,
            OUTPUT_FORMAT_LABELS[value.outputFormat].hint.en,
          )}
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-danger/40 bg-danger/5 px-3 py-2 text-danger">
          {error}
        </div>
      )}
    </div>
  );
}
