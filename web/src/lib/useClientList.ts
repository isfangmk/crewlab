// 客户端列表的搜索→排序→分页三件套：多个列表页曾各写一遍同样结构，
// 只把「搜索哪些字段」「按哪个时间排序」作为参数传入，骨架收口于此。

import { useMemo } from 'react';
import { compareNullableTime } from '@/lib/sort';

export function useClientList<T>({
  items,
  query,
  searchFields,
  sortTime,
  sortDir,
  page,
  pageSize,
  extraFilter,
}: {
  items: T[] | null;
  query: string;
  searchFields: (row: T) => (string | null | undefined)[];
  sortTime: (row: T) => string | null | undefined;
  sortDir: 'asc' | 'desc';
  page: number;
  pageSize: number;
  extraFilter?: (row: T) => boolean;
}) {
  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return (items ?? []).filter(
      (row) =>
        (extraFilter?.(row) ?? true) &&
        (needle === '' ||
          searchFields(row).some((value) => (value ?? '').toLowerCase().includes(needle))),
    );
  }, [items, query, searchFields, extraFilter]);
  const sorted = useMemo(
    () => [...filtered].sort((a, b) => compareNullableTime(sortTime(a), sortTime(b), sortDir)),
    [filtered, sortTime, sortDir],
  );
  const pageCount = Math.max(1, Math.ceil(sorted.length / pageSize));
  const safePage = Math.min(page, pageCount - 1);
  const paged = sorted.slice(safePage * pageSize, (safePage + 1) * pageSize);
  return { filtered, sorted, paged, pageCount, safePage };
}
