// 人设模板的三块（正文 / 关键提醒 / 输出格式）必须齐全：只填正文的模板等于让用户以为配好了。
import { describe, expect, it } from 'vitest';

import { OUTPUT_FORMATS } from '@/api/agents';
import { PERSONA_TEMPLATES } from './personaTemplates';

describe('personaTemplates', () => {
  it('每条模板都有正文、关键提醒与合法输出格式', () => {
    expect(PERSONA_TEMPLATES.length).toBeGreaterThan(0);
    for (const tpl of PERSONA_TEMPLATES) {
      expect(tpl.id).not.toBe('');
      expect(tpl.zh).not.toBe('');
      expect(tpl.en).not.toBe('');
      expect(tpl.prompt.trim()).not.toBe('');
      expect(tpl.criticalReminder.trim()).not.toBe('');
      expect(OUTPUT_FORMATS).toContain(tpl.outputFormat);
    }
  });

  it('模板 id 唯一', () => {
    const ids = PERSONA_TEMPLATES.map((tpl) => tpl.id);
    expect(new Set(ids).size).toBe(ids.length);
  });
});
