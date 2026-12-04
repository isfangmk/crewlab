import type { ReactNode } from 'react';
import { Label } from './Label';

type FieldProps = {
  label: string;
  required?: boolean;
  children: ReactNode;
};

export function Field({ label, required, children }: FieldProps) {
  return (
    <Label className="block">
      <div className="mb-1 text-[11px] font-medium uppercase tracking-wide text-zinc-400">
        {label}
        {required && <span className="ml-0.5 text-danger">*</span>}
      </div>
      {children}
    </Label>
  );
}

// 复合字段（多个控件）不能用 <label> 包裹：<label> 会把整段文字算成内部第一个控件的可访问名。
export function FieldGroup({ label, required, children }: FieldProps) {
  return (
    <div>
      <div className="mb-2 text-[11px] font-medium uppercase tracking-wide text-zinc-400">
        {label}
        {required && <span className="ml-0.5 text-danger">*</span>}
      </div>
      {children}
    </div>
  );
}
