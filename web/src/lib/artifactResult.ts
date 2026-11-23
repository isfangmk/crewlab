// run_python 工具结果里是否带产出物。
// 与 interpreterArtifactsOf 同一口径：result.artifacts 是非空数组才算有产物。
// 侧栏据此决定是否自动展开——只 print 不产文件时 artifacts 为空，不应弹面板。

import type { InterpreterArtifact } from '@/components/InterpreterArtifacts';

export function toolResultHasArtifacts(result: unknown): boolean {
  if (typeof result !== 'object' || result === null) return false;
  const artifacts = (result as { artifacts?: unknown }).artifacts;
  return Array.isArray(artifacts) && artifacts.length > 0;
}

/** 从 run_python 工具结果取出产出物列表；对话气泡与轨迹账本共用同一口径。 */
export function interpreterArtifactsOf(call: {
  name?: string;
  result?: unknown;
}): InterpreterArtifact[] {
  if (call.name !== 'run_python' || typeof call.result !== 'object' || call.result === null) return [];
  const artifacts = (call.result as { artifacts?: unknown }).artifacts;
  if (!Array.isArray(artifacts)) return [];
  return artifacts.filter(
    (item): item is InterpreterArtifact => typeof item === 'object' && item !== null,
  );
}
