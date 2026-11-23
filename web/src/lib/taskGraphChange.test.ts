/** 对话改图审批卡的可读 diff 投影测试：纯函数、覆盖五种变更与非法输入回退。 */
import { describe, expect, it } from 'vitest';
import { describeGraphChange, parseGraphChangeLines } from './taskGraphChange';

const t = (zh: string, _en: string) => zh;

describe('parseGraphChangeLines', () => {
  it('解析全部五种变更为可读行', () => {
    const args = {
      changes_json: JSON.stringify([
        { op: 'add_node', node: { id: 'c', name: '查日志' } },
        { op: 'update_node', id: 'a', name: '改名' },
        { op: 'remove_node', id: 'b' },
        { op: 'add_edge', source: 'a', target: 'c' },
        { op: 'remove_edge', source: 'a', target: 'b' },
      ]),
    };
    const lines = parseGraphChangeLines(args);
    expect(lines).toHaveLength(5);
    expect(lines!.map((l) => describeGraphChange(l, t))).toEqual([
      '新增节点「查日志」',
      '修改节点 a 的名称',
      '删除节点 b',
      '新增依赖 a → c',
      '移除依赖 a → b',
    ]);
  });

  it('add_node 无名时回退显示 id', () => {
    const lines = parseGraphChangeLines({ changes_json: '[{"op":"add_node","node":{"id":"d"}}]' });
    expect(describeGraphChange(lines![0], t)).toBe('新增节点「d」');
  });

  it('update_node 多字段用顿号连接', () => {
    const args = {
      changes_json: '[{"op":"update_node","id":"a","name":"新名","instruction":"新指令"}]',
    };
    const lines = parseGraphChangeLines(args);
    expect(describeGraphChange(lines![0], t)).toBe('修改节点 a 的名称、指令');
  });

  it.each([
    ['非法 JSON', { changes_json: '{bad' }],
    ['非数组', { changes_json: '{"op":"remove_node","id":"a"}' }],
    ['缺字段', { changes_json: '[{"op":"remove_node"}]' }],
    ['未知 op', { changes_json: '[{"op":"foobar"}]' }],
    ['无 changes_json', { title: 'x' }],
    ['arguments 非对象', 'not-an-object'],
  ])('%s 时返回 null 让卡片回退原始 JSON', (_label, args) => {
    expect(parseGraphChangeLines(args)).toBeNull();
  });
});
