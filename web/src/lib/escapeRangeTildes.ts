// 正文预处理：模型常用单个 ~ 表示数值/时间范围（87~92、6~9、22:12~22:13），
// remark-gfm 会把两个单 ~ 配对成删除线，划掉中间文字。范围里的单 ~ 转义为 \~，
// 真正的 ~~删除线~~ 保持不变。所有 assistant 正文统一经此处理后再渲染 markdown。

const RANGE_TILDE_RE = /(?<!~)~(?![~])/g;

/** 把数字/时间范围里的单 ~ 转义，避免被 GFM 误判为删除线；成对的 ~~ 不动。 */

export function escapeRangeTildes(text: string): string {
  return text.replace(RANGE_TILDE_RE, (match, offset: number, source: string) => {
    // 成对波浪 ~~（删除线语法）不处理
    if (source[offset - 1] === '~' || source[offset + 1] === '~') return match;
    const before = source[offset - 1];
    const after = source[offset + 1];
    // 仅当两侧都是数字/时间字符时视为范围：87~92、6~9、22:12~22:13
    if (before !== undefined && after !== undefined && /\d/.test(before) && /\d/.test(after)) {
      return '\\~';
    }
    return match;
  });
}
