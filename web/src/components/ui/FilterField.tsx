import type { ReactNode } from 'react';
import { cn } from '@/lib/cn';
import { Label } from './Label';

// 横向筛选条的字段外框，统一承载字段名与内嵌控件。
export function FilterField({ label, children, className }: { label: ReactNode; children: ReactNode; className?: string }) {
  return <Label data-slot="filter-field" className={cn('og-filter-field', className)}>
    <span className="og-filter-caption">{label}</span>
    {children}
  </Label>;
}
