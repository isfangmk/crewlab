// Knowledge 页面测试 — 覆盖「点击标题查看正文 + 编辑保存」链路：
//   1. 内置(vault)文档点标题 → 只读查看器拉取并渲染 markdown 正文
//   2. 查看器「复制为组织文档」→ 预填编辑表单 → 保存为新建组织文档
//   3. 组织(manual)文档点「编辑」→ 编辑表单，PATCH 保存
//   4. 检索命中块：展示分道得分，点击结果打开文档并选中命中块
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { http, HttpResponse } from 'msw';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import KnowledgePage from './Knowledge';
import { server } from '@/test/msw-server';

// 页面用 useSearchParams 处理 ?doc= 深链，测试需包 Router。
function renderPage(initialEntries: string[] = ['/knowledge']) {
  return render(
    <MemoryRouter initialEntries={initialEntries}>
      <KnowledgePage />
    </MemoryRouter>,
  );
}

// client.ts / api/knowledge.ts 只需要 token 取值与 401 兜底；测试里全部打桩。
vi.mock('@/store/auth', () => ({
  useAuth: Object.assign(
    <T,>(selector: (s: { role: string }) => T): T => selector({ role: 'admin' }),
    { getState: () => ({ logout: () => {} }) },
  ),
  getToken: () => null,
  
}));

const vaultDoc = {
  id: '101',
  source_type: 'vault',
  title: 'Host Metric Alerts Runbook',
  url: 'alerts/host-metrics.md',
  path: 'alerts',
  enabled: true,
  created_at: '2026-06-01T00:00:00Z',
  updated_at: '2026-06-01T00:00:00Z',
};

const vaultContent =
  '# Runbook 正文\n\n第一步：查看告警上下文\n\n' +
  '| Severity | Acknowledge |\n|---|---|\n| SEV1 | < 5 min |\n';

const manualDoc = {
  id: '202',
  source_type: 'manual',
  title: '组织 SOP',
  content: '原有正文',
  path: '',
  enabled: true,
  created_at: '2026-06-01T00:00:00Z',
  updated_at: '2026-06-01T00:00:00Z',
  chunk_count: 2,
  content_chars: 4,
  content_bytes: 12,
  indexed_at: '2026-06-01T00:00:00Z',
  source_filename: null,
  source_mime: null,
  source_bytes: null,
  hit_count: 3,
  last_hit_at: '2026-06-02T03:04:00Z',
};

const listURL = '/api/v1/knowledge/docs';
const searchURL = '/api/v1/knowledge/search';
const pathsURL = '/api/v1/knowledge/paths';

// 目录树数据：按来源组分别聚合（builtin=true 只算 vault，false 只算组织文档）
function usePathHandlers() {
  server.use(
    http.get(pathsURL, ({ request }) => {
      const builtin = new URL(request.url).searchParams.get('builtin');
      const rows = builtin === 'true' ? [{ path: 'alerts', count: 1 }] : [{ path: '', count: 1 }];
      return HttpResponse.json({ items: rows, total: builtin === 'true' ? 1 : 1 });
    }),
  );
}

// 检索定位测试用文档：命中块在正文中间，便于断言选中区间
const searchContent =
  '# DNS 排查\n\n先确认解析链路。\n\n第三步：检查 DNS 解析结果\n\n结尾段落。';
const searchDoc = {
  id: '404',
  source_type: 'manual',
  title: 'DNS 排查手册',
  path: '网络/DNS',
  enabled: true,
  created_at: '2026-06-01T00:00:00Z',
  updated_at: '2026-06-01T00:00:00Z',
};

function useBaseHandlers() {
  server.use(
    // 列表按来源组筛选（builtin=true 只返回 vault，false 只返回组织文档）
    http.get(listURL, ({ request }) => {
      const builtin = new URL(request.url).searchParams.get('builtin');
      const items =
        builtin === 'true' ? [vaultDoc] : builtin === 'false' ? [manualDoc] : [vaultDoc, manualDoc];
      return HttpResponse.json({ items, total: items.length });
    }),
    http.get(`${listURL}/101`, () =>
      HttpResponse.json({ ...vaultDoc, content: vaultContent }),
    ),
    http.get(`${listURL}/202`, () =>
      HttpResponse.json({ ...manualDoc }),
    ),
  );
}

describe('KnowledgePage', () => {
  beforeEach(() => {
    // 固定语言，断言中文文案不受运行机器时区/浏览器语言影响。
    localStorage.setItem('ongrid-locale', 'zh-CN');
    useBaseHandlers();
    usePathHandlers();
  });

  // 右侧文档列表默认在「组织」作用域；先点侧边栏「内置知识库」切过去。
  async function openBuiltinScope() {
    // ^锚定避免命中「从云端同步内置知识库…」的同步按钮
    await userEvent.click(await screen.findByRole('button', { name: /^内置知识库/ }));
  }

  // 语义检索是页级视图：切到「语义检索」标签后才出现检索框。
  async function openSearchView() {
    await userEvent.click(await screen.findByRole('tab', { name: '语义检索' }));
  }

  // 详情入口统一为「点标题」；编辑是行内动作，整行不再响应点击。
  async function clickDocTitle(title: string) {
    await userEvent.click(await screen.findByRole('button', { name: title }));
  }

  // 行内编辑动作的可访问名带文档标题（「编辑 DNS 排查手册」），按前缀匹配。
  async function clickRowAction(title: string, action: '编辑') {
    const row = (await screen.findByText(title)).closest('.group');
    if (!(row instanceof HTMLElement)) throw new Error(`doc row not found: ${title}`);
    await userEvent.click(within(row).getByRole('button', { name: new RegExp(`^${action}`) }));
  }

  it('回答引用深链 /knowledge?doc=：进入即打开该文档并渲染正文', async () => {
    renderPage(['/knowledge?doc=101']);

    // 无需手动切换来源组/点标题：深链直接打开对应文档的查看器
    expect(await screen.findByText('第一步：查看告警上下文')).toBeInTheDocument();
    expect(screen.getAllByRole('table').length).toBeGreaterThan(0);
    expect(screen.getByRole('button', { name: /复制为组织文档/ })).toBeInTheDocument();
  });

  it('点击内置文档标题打开只读查看器并渲染正文', async () => {
    renderPage();
    await openBuiltinScope();
    await clickDocTitle('Host Metric Alerts Runbook');

    // 查看器：拉取 GET /knowledge/docs/:id 并渲染 markdown 正文
    expect(await screen.findByText('第一步：查看告警上下文')).toBeInTheDocument();
    // GFM 表格渲染为真 <table>（remark-gfm），而非一行竖线文本
    expect(screen.getByRole('table')).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: 'Severity' })).toBeInTheDocument();
    expect(screen.getByRole('cell', { name: '< 5 min' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /复制为组织文档/ })).toBeInTheDocument();
    // 只读：没有「保存」按钮
    expect(screen.queryByRole('button', { name: '保存' })).not.toBeInTheDocument();
  });

  it('frontmatter 不渲染为标题，元信息以弱化 key/value 展示', async () => {
    server.use(
      http.get(`${listURL}/101`, () =>
        HttpResponse.json({
          ...vaultDoc,
          content: '---\ntitle: Linux Memory Model\ntags: [linux, memory]\n---\n\n正文内容',
        }),
      ),
    );
    renderPage();
    await openBuiltinScope();
    await clickDocTitle('Host Metric Alerts Runbook');

    expect(await screen.findByText('正文内容')).toBeInTheDocument();
    // 元信息行存在（dt/dd），tags 拆成单个 chip
    expect(screen.getByText('Linux Memory Model')).toBeInTheDocument();
    expect(screen.getByText('linux')).toBeInTheDocument();
    expect(screen.getByText('memory')).toBeInTheDocument();
    // 不再被 setext 语法渲染成 <h2> 粗体标题
    expect(
      screen.queryByRole('heading', { name: /Linux Memory Model/ }),
    ).not.toBeInTheDocument();
  });

  it('复制为组织文档：预填表单并 POST 新建', async () => {
    let createdBody: Record<string, unknown> | null = null;
    server.use(
      http.post(listURL, async ({ request }) => {
        createdBody = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({
          ...manualDoc,
          id: '303',
          title: createdBody.title,
        });
      }),
    );

    renderPage();
    await openBuiltinScope();
    await clickDocTitle('Host Metric Alerts Runbook');
    await screen.findByText('第一步：查看告警上下文');
    await userEvent.click(screen.getByRole('button', { name: /复制为组织文档/ }));

    // 表单预填了原标题与正文
    const titleInput = await screen.findByDisplayValue('Host Metric Alerts Runbook');
    expect(titleInput).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: '保存' }));

    await waitFor(() => expect(createdBody).not.toBeNull());
    expect(createdBody).toMatchObject({
      title: 'Host Metric Alerts Runbook',
      // 提交时 trim：fixture 末尾的换行不入库
      content: vaultContent.trim(),
      path: 'alerts',
    });
    // 来源 url（builtin/repo 文件路径）不带入副本
    expect(createdBody).not.toHaveProperty('url');
  });

  it('文档启停：切换开关只 PATCH enabled，索引统计不丢失', async () => {
    let toggleBody: Record<string, unknown> | null = null;
    server.use(
      http.patch(`${listURL}/202/enabled`, async ({ request }) => {
        toggleBody = (await request.json()) as Record<string, unknown>;
        // 后端 wire 文档不含列表统计字段：前端必须合并而不是覆盖
        const wire = { ...manualDoc } as Record<string, unknown>;
        for (const key of ['chunk_count', 'content_chars', 'content_bytes', 'indexed_at']) {
          delete wire[key];
        }
        return HttpResponse.json({ ...wire, enabled: false });
      }),
    );

    renderPage();
    const toggle = await screen.findByRole('switch', { name: /^参与检索/ });
    await userEvent.click(toggle);

    await waitFor(() => expect(toggleBody).toEqual({ enabled: false }));
    expect(await screen.findByText('已停用')).toBeInTheDocument();
    expect(screen.getByText('2 块')).toBeInTheDocument();
    expect(screen.getByText('12.0 B')).toBeInTheDocument();
    expect(screen.getByText('已索引')).toBeInTheDocument();
  });

  it('文档行：状态用语义胶囊兼开关，停用不再整行变灰', async () => {
    renderPage();
    const toggle = await screen.findByRole('switch', { name: /^参与检索/ });
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    expect(toggle).toHaveTextContent('参与检索');

    const row = toggle.closest('tr');
    expect(row).not.toBeNull();
    expect(row).not.toHaveClass('opacity-60');
    // 类型字形与来源胶囊分层展示，元信息不再是一片同级灰字
    expect(within(row as HTMLElement).getByText('MD')).toBeInTheDocument();
    expect(within(row as HTMLElement).getByText('手动')).toBeInTheDocument();
  });

  it('索引列：展示分块数、文件大小、已索引状态与命中次数', async () => {
    renderPage();
    expect(await screen.findByText('2 块')).toBeInTheDocument();
    expect(screen.getByText('12.0 B')).toBeInTheDocument();
    expect(screen.getByText('已索引')).toBeInTheDocument();
    expect(screen.getByText('3 次命中')).toBeInTheDocument();
  });

  it('元信息行：只展示文件名，大小统一由索引列展示', async () => {
    server.use(
      http.get(listURL, () =>
        HttpResponse.json({
          items: [
            {
              ...manualDoc,
              source_type: 'upload',
              source_filename: '巡检记录.pdf',
              source_mime: 'application/pdf',
              source_bytes: 253952,
            },
          ],
          total: 1,
        }),
      ),
    );
    renderPage();
    expect(await screen.findByText('巡检记录.pdf')).toBeInTheDocument();
    expect(screen.getByText('PDF')).toBeInTheDocument();
    // 大小只在索引列出现一次，元信息行不再重复
    expect(screen.getByText('12.0 B')).toBeInTheDocument();
    expect(screen.queryByText(/248\.0 KB/)).not.toBeInTheDocument();
  });

  it('类型标签：按文件扩展名区分语义色', async () => {
    server.use(
      http.get(listURL, () =>
        HttpResponse.json({
          items: [
            { ...manualDoc, id: 'md-doc', title: 'MD 文档', source_filename: 'spec.md' },
            { ...manualDoc, id: 'txt-doc', title: 'TXT 文档', source_filename: 'note.txt' },
            { ...manualDoc, id: 'pdf-doc', title: 'PDF 文档', source_filename: 'manual.pdf' },
            { ...manualDoc, id: 'word-doc', title: 'DOC 文档', source_filename: 'guide.docx' },
            { ...manualDoc, id: 'zip-doc', title: 'ZIP 文档', source_filename: 'data.zip' },
          ],
          total: 5,
        }),
      ),
    );
    renderPage();
    const toneOf = (label: string) =>
      screen.getByText(label).closest('[data-slot="badge"]')?.getAttribute('data-tone');
    expect(await screen.findByText('MD')).toBeInTheDocument();
    expect(toneOf('MD')).toBe('accent');
    expect(toneOf('TXT')).toBe('info');
    expect(toneOf('PDF')).toBe('warning');
    expect(toneOf('DOC')).toBe('success');
    // 未知后缀用中性兜底，不硬猜成 MD
    expect(toneOf('FILE')).toBe('default');
  });

  it('上传文档编辑表单：来源文件展示原件名且只读', async () => {
    const upload = {
      ...manualDoc,
      id: '707',
      source_type: 'upload',
      title: '巡检记录',
      source_filename: '巡检记录.pdf',
      source_mime: 'application/pdf',
    };
    server.use(
      http.get(listURL, () => HttpResponse.json({ items: [upload], total: 1 })),
      http.get(`${listURL}/707`, () => HttpResponse.json({ ...upload, content: '巡检正文' })),
    );
    renderPage();
    await clickRowAction('巡检记录', '编辑');

    // 上传文档的 url 为空，来源必须是原件名；且后端不接受改 url，输入框只读
    const source = await screen.findByDisplayValue('巡检记录.pdf');
    expect(source).toHaveAttribute('readonly');
  });

  it('索引列：0 块文档标为未索引', async () => {
    server.use(
      http.get(listURL, () =>
        HttpResponse.json({ items: [{ ...manualDoc, chunk_count: 0, indexed_at: null }], total: 1 }),
      ),
    );
    renderPage();
    expect(await screen.findByText('0 块')).toBeInTheDocument();
    expect(screen.getByText('未索引')).toBeInTheDocument();
  });

  it('检索命中块：展示分道得分，点击结果打开文档并选中命中块', async () => {
    server.use(
      http.get(searchURL, () =>
        HttpResponse.json({
          items: [
            {
              doc: searchDoc,
              score: 0.0328,
              vector_score: 0.8123,
              keyword_rank: 2,
              chunk_index: 3,
              excerpt: '第三步：检查 DNS 解析结果',
            },
          ],
          total: 1,
        }),
      ),
      http.get(`${listURL}/404`, () =>
        HttpResponse.json({ ...searchDoc, content: searchContent }),
      ),
    );

    renderPage();
    // 语义检索是独立的页级视图：先切到「语义检索」标签，再输入关键词
    await openSearchView();
    await userEvent.type(
      await screen.findByPlaceholderText(/语义检索：组织知识库/),
      'DNS{Enter}',
    );

    // 结果卡展示向量相似度、关键词排名与 RRF 融合分（标签与数值分属不同节点）
    expect(await screen.findByText(/向量相似度/)).toHaveTextContent(/向量相似度 0\.812/);
    expect(screen.getByText(/关键词排名/)).toHaveTextContent(/关键词排名 #2/);
    expect(screen.getByText('RRF')).toHaveTextContent(/RRF 0\.0328/);

    // 点击结果 → 拉取正文，命中块在正文中被选中
    await userEvent.click(screen.getByRole('button', { name: /DNS 排查手册/ }));
    expect(await screen.findByText('检索命中块 4，已在正文中选中')).toBeInTheDocument();
    // 正文 textarea 的值包含换行，getByDisplayValue 的字符串匹配不做归一化，改用 label 定位
    const body = screen.getByRole('textbox', { name: /内容（markdown）/ });
    expect(body).toHaveValue(searchContent);
    const start = searchContent.indexOf('第三步：检查 DNS 解析结果');
    expect(body).toHaveProperty('selectionStart', start);
    expect(body).toHaveProperty('selectionEnd', start + '第三步：检查 DNS 解析结果'.length);
  });

  it('来源筛选：把 source_type 交给服务端，并带进语义检索', async () => {
    const uploadDoc = {
      id: '505',
      source_type: 'upload',
      title: '上传的巡检记录',
      path: '运维',
      enabled: true,
      created_at: '2026-06-01T00:00:00Z',
      updated_at: '2026-06-02T00:00:00Z',
    };
    let searchURLSeen = '';
    let listURLSeen = '';
    server.use(
      http.get(listURL, ({ request }) => {
        listURLSeen = request.url;
        const sourceType = new URL(request.url).searchParams.get('source_type');
        // 服务端按来源过滤：只有 upload 才返回上传文档
        const items = sourceType === 'upload' ? [uploadDoc] : [manualDoc, uploadDoc];
        return HttpResponse.json({ items, total: items.length });
      }),
      http.get(searchURL, ({ request }) => {
        searchURLSeen = request.url;
        return HttpResponse.json({ items: [], total: 0 });
      }),
    );

    renderPage();
    // 组织分组下默认列出全部来源：手动与上传都在
    expect(await screen.findByText('组织 SOP')).toBeInTheDocument();
    expect(screen.getByText('上传的巡检记录')).toBeInTheDocument();

    // 切到「上传」：筛选条件交给服务端（列表请求带 source_type=upload）
    await userEvent.click(screen.getByRole('combobox', { name: '来源' }));
    await userEvent.click(await screen.findByRole('option', { name: '上传' }));
    await waitFor(() => expect(listURLSeen).toContain('source_type=upload'));

    // 检索沿用同一来源条件
    await openSearchView();
    await userEvent.type(screen.getByPlaceholderText(/语义检索：组织知识库/), '巡检{Enter}');
    await waitFor(() => expect(searchURLSeen).toContain('source_type=upload'));
  });

  it('文档标题筛选：走服务端 q 参数，与语义检索输入框分开', async () => {
    let listURLSeen = '';
    server.use(
      http.get(listURL, ({ request }) => {
        listURLSeen = request.url;
        const q = new URL(request.url).searchParams.get('q');
        const items = q === 'DNS' ? [searchDoc] : [manualDoc];
        return HttpResponse.json({ items, total: items.length });
      }),
    );

    renderPage();
    // 标题筛选框：按标题筛文档
    const titleFilter = await screen.findByPlaceholderText(/按文档标题筛选/);
    // 语义检索是另一个页级视图：切过去才有检索框，两者互不干扰
    expect(screen.queryByPlaceholderText(/语义检索：组织知识库/)).not.toBeInTheDocument();

    await userEvent.type(titleFilter, 'DNS');
    await waitFor(() => expect(listURLSeen).toContain('q=DNS'));
  });

  it('试调旋钮：RRF 阈值 / 范围模式 / 返回条数透传进检索请求', async () => {
    let searchURLSeen = '';
    server.use(
      http.get(searchURL, ({ request }) => {
        searchURLSeen = request.url;
        return HttpResponse.json({ items: [], total: 0 });
      }),
    );

    renderPage();
    await openSearchView();

    await userEvent.click(screen.getByRole('combobox', { name: '返回条数' }));
    await userEvent.click(await screen.findByRole('option', { name: '20' }));
    await userEvent.type(screen.getByRole('spinbutton', { name: 'RRF 阈值覆盖' }), '0.02');
    await userEvent.click(screen.getByRole('combobox', { name: '范围模式' }));
    await userEvent.click(await screen.findByRole('option', { name: '全库' }));

    await userEvent.type(screen.getByPlaceholderText(/语义检索：全库/), '巡检{Enter}');
    await waitFor(() => expect(searchURLSeen).not.toBe(''));
    const params = new URL(searchURLSeen).searchParams;
    expect(params.get('limit')).toBe('20');
    expect(params.get('min_score')).toBe('0.02');
    // 全库范围不叠加浏览上下文（目录 / 来源组）
    expect(params.get('path_prefix')).toBeNull();
    expect(params.get('builtin')).toBeNull();
    expect(params.get('scope_path')).toBeNull();
  });

  it('按助理范围：knowledge_scope 转成 scope 参数', async () => {
    let searchURLSeen = '';
    server.use(
      http.get('/api/v1/agents', () =>
        HttpResponse.json({
          items: [
            {
              name: 'ops',
              display_name: '运维助理',
              knowledge_scope: { paths: ['ops'], doc_ids: ['doc-1'] },
            },
          ],
          total: 1,
        }),
      ),
      http.get(searchURL, ({ request }) => {
        searchURLSeen = request.url;
        return HttpResponse.json({ items: [], total: 0 });
      }),
    );

    renderPage();
    await openSearchView();
    await userEvent.click(await screen.findByRole('combobox', { name: '范围模式' }));
    await userEvent.click(await screen.findByRole('option', { name: '按助理范围' }));
    await userEvent.click(await screen.findByRole('combobox', { name: '助理' }));
    await userEvent.click(await screen.findByRole('option', { name: '运维助理（ops）' }));

    await userEvent.type(screen.getByPlaceholderText(/语义检索：助理 运维助理（ops） 的知识范围/), '巡检{Enter}');
    await waitFor(() => expect(searchURLSeen).not.toBe(''));
    const params = new URL(searchURLSeen).searchParams;
    expect(params.getAll('scope_path')).toEqual(['ops']);
    expect(params.getAll('scope_doc')).toEqual(['doc-1']);
    expect(params.get('path_prefix')).toBeNull();
    expect(params.get('builtin')).toBeNull();
  });

  it('阈值非法显式报错，不发检索请求', async () => {
    let searchCalls = 0;
    server.use(
      http.get(searchURL, () => {
        searchCalls += 1;
        return HttpResponse.json({ items: [], total: 0 });
      }),
    );

    renderPage();
    await openSearchView();
    await userEvent.type(screen.getByRole('spinbutton', { name: 'RRF 阈值覆盖' }), '-1');
    await userEvent.type(screen.getByPlaceholderText(/语义检索：组织知识库/), '巡检{Enter}');

    expect(await screen.findByText('RRF 阈值必须是 >= 0 的数字')).toBeInTheDocument();
    expect(searchCalls).toBe(0);
  });

  it('空态文案是当前查询词，请求在途显示检索中', async () => {
    let call = 0;
    server.use(
      http.get(searchURL, async () => {
        call += 1;
        // 第二次请求人为放慢，制造「在途」窗口
        if (call === 2) await new Promise((resolve) => setTimeout(resolve, 300));
        return HttpResponse.json({ items: [], total: 0 });
      }),
    );

    renderPage();
    await openSearchView();
    const input = await screen.findByPlaceholderText(/语义检索：组织知识库/);

    await userEvent.type(input, '旧词{Enter}');
    expect(await screen.findByText('没有命中「旧词」的切块')).toBeInTheDocument();

    await userEvent.clear(input);
    await userEvent.type(input, '新词{Enter}');
    // 在途：显示检索中（带当前查询词），不再挂着上一次查询词的空态
    expect(await screen.findByText('正在检索「新词」')).toBeInTheDocument();
    expect(screen.queryByText('没有命中「旧词」的切块')).not.toBeInTheDocument();
    // 完成后空态文案是当前查询词
    expect(await screen.findByText('没有命中「新词」的切块')).toBeInTheDocument();
  });

  it('更新时间列：显示完整日期时间并按列排序', async () => {
    const newer = {
      id: '601',
      source_type: 'manual',
      title: '较新的文档',
      path: '',
      enabled: true,
      created_at: '2026-06-01T00:00:00Z',
      updated_at: '2026-08-02T03:04:00Z',
    };
    const older = {
      id: '602',
      source_type: 'manual',
      title: '较旧的文档',
      path: '',
      enabled: true,
      created_at: '2026-05-01T00:00:00Z',
      updated_at: '2026-01-02T03:04:00Z',
    };
    let sortDirSeen = '';
    server.use(
      http.get(listURL, ({ request }) => {
        // 排序交给服务端：按 sort_dir 返回对应顺序
        sortDirSeen = new URL(request.url).searchParams.get('sort_dir') ?? '';
        const items = sortDirSeen === 'asc' ? [older, newer] : [newer, older];
        return HttpResponse.json({ items, total: 2 });
      }),
    );

    renderPage();
    await screen.findByText('较新的文档');

    const bodyRows = () => [...document.querySelectorAll('tbody tr')];
    const firstTitle = () => bodyRows()[0].querySelector('td:nth-child(2)')?.textContent ?? '';

    // 默认按最近更新在前（倒序），与后端默认排序一致
    expect(firstTitle()).toContain('较新的文档');
    expect(sortDirSeen).toBe('desc');
    // 时间列是完整日期时间，不出现「N 天前」这类相对时间
    expect(document.body.textContent).not.toMatch(/天前|小时前|分钟前/);

    // 点列头切到正序
    await userEvent.click(screen.getByRole('button', { name: /更新时间/ }));
    await waitFor(() => expect(sortDirSeen).toBe('asc'));
    await waitFor(() => expect(firstTitle()).toContain('较旧的文档'));

    // 再点回倒序
    await userEvent.click(screen.getByRole('button', { name: /更新时间/ }));
    await waitFor(() => expect(sortDirSeen).toBe('desc'));
    await waitFor(() => expect(firstTitle()).toContain('较新的文档'));
  });

  it('组织文档点标题进查看器，可在查看器里直接切到编辑', async () => {
    server.use(
      http.get(`${listURL}/202`, () => HttpResponse.json({ ...manualDoc, content: '原有正文' })),
    );

    renderPage();
    await clickDocTitle('组织 SOP');

    // 查看器：渲染 markdown 正文，且没有「复制为组织文档」（那是内置/repo 才有的）
    expect(await screen.findByText('原有正文')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /复制为组织文档/ })).not.toBeInTheDocument();

    // 查看器底部给「编辑」入口，就地切到编辑表单
    await userEvent.click(screen.getByRole('button', { name: '编辑' }));
    expect(await screen.findByDisplayValue('原有正文')).toBeInTheDocument();
  });

  it('组织文档点击编辑进入表单并 PATCH 保存', async () => {
    let patchedBody: Record<string, unknown> | null = null;
    server.use(
      http.patch(`${listURL}/202`, async ({ request }) => {
        patchedBody = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ ...manualDoc, ...patchedBody });
      }),
    );

    renderPage();
    await clickRowAction('组织 SOP', '编辑');

    const body = await screen.findByDisplayValue('原有正文');
    await userEvent.clear(body);
    await userEvent.type(body, '更新后的正文');
    await userEvent.click(screen.getByRole('button', { name: '保存' }));

    await waitFor(() => expect(patchedBody).not.toBeNull());
    expect(patchedBody).toMatchObject({ title: '组织 SOP', content: '更新后的正文' });
  });
});
