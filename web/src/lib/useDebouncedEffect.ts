// 防抖副作用：多个列表页在筛选变化时延迟 250ms 重新加载，写法逐字相同。
// deps 由调用方传入，body 统一在这里做 setTimeout + 清理。

import { useEffect, type DependencyList } from 'react';

export function useDebouncedEffect(effect: () => void, deps: DependencyList, ms = 250): void {
  useEffect(() => {
    const timer = window.setTimeout(effect, ms);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
}
