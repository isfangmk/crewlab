import { useState } from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Plus, Trash2 } from 'lucide-react';
import { describe, expect, it, vi } from 'vitest';
import { FilterBar, FilterPill } from './FilterBar';
import { LoadingState } from './LoadingState';
import { Button } from './Button';
import { SearchInput } from './SearchInput';
import { Input } from './Input';
import { Select } from './Select';
import { FilterField } from './FilterField';
import { StatusPill } from './StatusPill';
import { TablePager } from './TableCard';
import { PaginationFooter } from './PaginationFooter';
import { RowAction, RowActionIcon } from './RowAction';
import { SectionCard } from './SectionCard';

describe('设计系统基础组件', () => {
  it('Button 的紧凑图标尺寸固定为 28x28', () => {
    render(<Button size="iconSm" aria-label="关闭">关闭</Button>);
    expect(screen.getByRole('button', { name: '关闭' })).toHaveAttribute('data-size', 'iconSm');
  });

  it('FilterBar 只在传入 footer 时渲染第二行', () => {
    const { container, rerender } = render(<FilterBar>第一行</FilterBar>);
    expect(container.querySelectorAll('section > div')).toHaveLength(1);

    rerender(
      <FilterBar footer={<span>已生效条件</span>}>第一行</FilterBar>,
    );
    expect(screen.getByText('已生效条件')).toBeInTheDocument();
    expect(container.querySelectorAll('section > div')).toHaveLength(2);
  });

  it('FilterPill 与 FilterField 统一 32px 高、12px 控件文字，无需页面覆写', () => {
    const { container } = render(
      <FilterBar>
        <FilterPill label="状态" active={false}>
          <Select label="状态筛选" value="all" onValueChange={() => {}} options={[{ value: 'all', label: '全部' }]} />
        </FilterPill>
        <FilterPill label="阈值" active={false}>
          <Input aria-label="阈值筛选" />
        </FilterPill>
        <FilterField label="来源">
          <Select label="来源" value="all" onValueChange={() => {}} options={[{ value: 'all', label: '全部' }]} />
        </FilterField>
      </FilterBar>,
    );
    expect(container.querySelectorAll('[data-slot="filter-pill"]')).toHaveLength(2);
    for (const pill of container.querySelectorAll('[data-slot="filter-pill"]')) {
      expect(pill).toHaveClass('h-8', 'text-[12px]');
      expect(pill.querySelector('.og-select-trigger, .og-input')).toBeInTheDocument();
    }
    expect(screen.getByRole('combobox', { name: '状态筛选' }).closest('[data-slot="filter-pill"]')).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: '阈值筛选' })).toHaveClass('og-input');
    expect(container.querySelector('[data-slot="filter-field"]')).toHaveClass('og-filter-field');
  });

  it('SearchInput 支持输入与一键清空', async () => {
    function Example() {
      const [value, setValue] = useState('');
      return <SearchInput value={value} onChange={setValue} placeholder="搜索工具" ariaLabel="搜索工具" />;
    }
    render(<Example />);
    const input = screen.getByPlaceholderText('搜索工具');
    expect(input).toHaveAttribute('data-size', 'sm');
    expect(input).toHaveClass('og-input', 'h-8', 'text-[12px]', 'rounded-md');
    expect(input.parentElement?.querySelector('svg')).toHaveAttribute('width', '13');
    await userEvent.type(input, 'mcp');
    expect(input).toHaveValue('mcp');
    const clear = screen.getByRole('button', { name: '清空搜索' });
    expect(clear).toHaveClass('h-7', 'w-7');
    expect(clear.querySelector('svg')).toHaveAttribute('width', '13');
    await userEvent.click(clear);
    expect(input).toHaveValue('');
    expect(screen.queryByRole('button', { name: '清空搜索' })).not.toBeInTheDocument();
  });

  it('Input 与 Select 使用共享尺寸语义，FilterField 不再自造输入框', () => {
    render(
      <FilterField label="状态">
        <Select label="状态" value="all" onValueChange={() => {}} size="sm" options={[{ value: 'all', label: '全部' }]} />
      </FilterField>,
    );
    expect(screen.getByLabelText('状态')).toHaveAttribute('data-size', 'sm');
    expect(screen.getByLabelText('状态')).toHaveClass('h-7', 'text-[11px]');
    expect(screen.getByLabelText('状态')).not.toHaveClass('text-xs');
    expect(screen.getByLabelText('状态').closest('[data-slot="filter-field"]')).toBeInTheDocument();
  });

  it('Input 默认保持表单尺寸并允许显式使用紧凑尺寸', () => {
    const { rerender } = render(<Input aria-label="名称" />);
    expect(screen.getByLabelText('名称')).toHaveAttribute('data-size', 'md');
    expect(screen.getByLabelText('名称')).toHaveClass('h-9', 'text-xs');
    rerender(<Input aria-label="名称" size="sm" />);
    expect(screen.getByLabelText('名称')).toHaveClass('h-8', 'text-[12px]');
  });

  it('StatusPill 用语义色渲染状态', () => {
    render(<StatusPill tone="danger" label="失败" pulse />);
    const pill = screen.getByText('失败').parentElement;
    expect(pill).toHaveClass('text-danger');
    expect(pill?.querySelector('span')).toHaveClass('bg-danger');
  });

  it('TablePager 展示区间并在首页禁用上一页', async () => {
    const onPageChange = vi.fn();
    render(
      <TablePager
        page={0}
        pageSize={20}
        total={45}
        shown={20}
        onPageChange={onPageChange}
      />,
    );
    expect(screen.getByText('1-20 / 共 45 条')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '上一页' })).toBeDisabled();
    await userEvent.click(screen.getByRole('button', { name: '下一页' }));
    expect(onPageChange).toHaveBeenCalledWith(1);
  });

  it('TablePager 在加载时禁用翻页，每页条数与文字使用 11px', () => {
    render(
      <TablePager
        page={1}
        pageSize={20}
        total={45}
        shown={20}
        loading
        pageSizeOptions={[20, 50]}
        onPageSizeChange={() => {}}
        onPageChange={() => {}}
      />,
    );
    expect(screen.getByLabelText('每页条数')).toHaveAttribute('data-size', 'sm');
    expect(screen.getByLabelText('每页条数')).toHaveClass('h-7', 'text-[11px]');
    expect(screen.getByText('21-40 / 共 45 条')).toHaveClass('text-[11px]', 'tabular-nums', 'text-zinc-500');
    expect(screen.getByText('2 / 3')).toHaveClass('text-[11px]', 'tabular-nums', 'text-zinc-400');
    expect(screen.getByRole('button', { name: '上一页' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '下一页' })).toBeDisabled();
    for (const name of ['上一页', '下一页']) {
      expect(screen.getByRole('button', { name })).toHaveAttribute('data-size', 'iconSm');
    }
  });

  it('TablePager 在末页禁用下一页', () => {
    render(
      <TablePager
        page={2}
        pageSize={20}
        total={45}
        shown={5}
        onPageChange={() => {}}
      />,
    );
    expect(screen.getByText('41-45 / 共 45 条')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '下一页' })).toBeDisabled();
  });

  it('PaginationFooter 统一 11px 数字排版、28px 按钮与禁用行为', async () => {
    const onPageChange = vi.fn();
    const { rerender } = render(
      <PaginationFooter page={0} pageSize={20} shown={20} total={45} onPageChange={onPageChange} />,
    );
    expect(screen.getByText('1-20 / 共 45 条')).toHaveClass('text-zinc-500');
    expect(screen.getByRole('navigation')).toHaveClass('text-[11px]', 'tabular-nums', 'text-zinc-500');
    expect(screen.getByRole('button', { name: '上一页' })).toBeDisabled();
    await userEvent.click(screen.getByRole('button', { name: '下一页' }));
    expect(onPageChange).toHaveBeenCalledWith(1);

    rerender(<PaginationFooter page={2} pageSize={20} shown={5} total={45} loading onPageChange={onPageChange} />);
    expect(screen.getByText('41-45 / 共 45 条')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '上一页' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '下一页' })).toBeDisabled();
    for (const name of ['上一页', '下一页']) {
      const button = screen.getByRole('button', { name });
      expect(button).toHaveAttribute('data-size', 'sm');
      expect(button).toHaveClass('og-button', 'text-[11px]', 'tabular-nums', 'text-zinc-500');
    }
  });

  it('RowAction 固定 28px 高与 11px 字号，危险动作只换语义色', () => {
    render(
      <>
        <RowAction icon={Plus} onClick={() => {}}>运行</RowAction>
        <RowAction icon={Trash2} tone="danger" onClick={() => {}}>删除</RowAction>
      </>,
    );
    const run = screen.getByRole('button', { name: '运行' });
    expect(run).toHaveClass('h-7', 'px-2', 'text-[11px]');
    const remove = screen.getByRole('button', { name: '删除' });
    expect(remove).toHaveClass('h-7', 'text-danger');
  });

  it('RowActionIcon 固定 28x28 并使用 label 作为无障碍名称', () => {
    render(<RowActionIcon icon={Trash2} label="删除" tone="danger" onClick={() => {}} />);
    const button = screen.getByRole('button', { name: '删除' });
    expect(button).toHaveClass('h-7', 'w-7');
    expect(button).toHaveAttribute('title', '删除');
  });

  it('LoadingState 统一加载文案、图标与行内布局', () => {
    const { rerender } = render(<LoadingState />);
    const status = screen.getByRole('status');
    expect(status).toHaveTextContent('加载中…');
    expect(status).toHaveClass('h-40', 'items-center', 'justify-center', 'text-[11px]', 'text-zinc-500');
    expect(status.querySelector('svg')).toHaveClass('animate-spin');
    expect(status.querySelector('svg')).toHaveAttribute('width', '12');
    expect(status.querySelector('svg')).toHaveAttribute('height', '12');

    rerender(<LoadingState label="加载明细…" inline className="mt-2" />);
    expect(screen.getByRole('status')).toHaveTextContent('加载明细…');
    expect(screen.getByRole('status')).toHaveClass('items-center', 'gap-2', 'mt-2');
    expect(screen.getByRole('status')).not.toHaveClass('h-40');
  });

  it('SectionCard 渲染标题、说明与底部操作条', () => {
    render(
      <SectionCard title="模型" description="对话模型唯一来源" footer={<button type="button">保存</button>}>
        内容
      </SectionCard>,
    );
    expect(screen.getByRole('heading', { name: '模型' })).toBeInTheDocument();
    expect(screen.getByText('对话模型唯一来源')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '保存' })).toBeInTheDocument();
  });
});
