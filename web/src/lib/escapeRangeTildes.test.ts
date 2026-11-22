// 数值/时间范围里的单 ~ 转义，避免 GFM 误判为删除线；真正的 ~~ 删除线保留。
import { describe, expect, it } from 'vitest';
import { escapeRangeTildes } from './escapeRangeTildes';

describe('escapeRangeTildes', () => {
  it('转义数字范围里的单 ~', () => {
    expect(escapeRangeTildes('87~92 条为致命')).toBe('87\\~92 条为致命');
    expect(escapeRangeTildes('6~9 分钟')).toBe('6\\~9 分钟');
  });

  it('转义时间范围里的单 ~', () => {
    expect(escapeRangeTildes('22:12~22:13 触发')).toBe('22:12\\~22:13 触发');
  });

  it('保留真正的 ~~ 删除线', () => {
    expect(escapeRangeTildes('这是~~删除~~内容')).toBe('这是~~删除~~内容');
  });

  it('不转义非数字范围的单 ~', () => {
    expect(escapeRangeTildes('a~b 波浪')).toBe('a~b 波浪');
  });

  it('整段正文：多个范围都转义，加粗不受影响', () => {
    const input = '每页 100 条中约 87~92 条为致命，呈**批量触发**的形态（单条存活多在 6~9 分钟），22:12~22:13 触发。';
    const out = escapeRangeTildes(input);
    expect(out).toContain('87\\~92');
    expect(out).toContain('6\\~9');
    expect(out).toContain('22:12\\~22:13');
    expect(out).toContain('**批量触发**');
  });
});
