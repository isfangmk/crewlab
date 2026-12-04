import { forwardRef, type InputHTMLAttributes } from 'react';
import { cn } from '@/lib/cn';

// 统一输入控件：保留原生校验、ref 与表单事件，尺寸由共享语义控制。
const SIZE_CLASS = {
  sm: 'h-8 text-[12px]',
  md: 'h-9 text-xs',
} as const;

export const Input = forwardRef<HTMLInputElement, Omit<InputHTMLAttributes<HTMLInputElement>, 'size'> & {
  variant?: 'default' | 'inset';
  size?: 'sm' | 'md';
}>(function Input({ className, variant = 'default', size = 'md', ...props }, ref) {
  return <input ref={ref} data-slot="input" data-variant={variant} data-size={size} {...props} className={cn('og-input', SIZE_CLASS[size], className)} />;
});
