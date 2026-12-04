// 运行时覆盖率 API（仅 coverage 启动模式返回数据）

import { request } from './client';

export type CoverageSummary = {
  covered_lines: number;
  missing_lines: number;
  percent_covered: number;
  percent_covered_display: string;
};

// 逐文件 summary 不带 percent_covered_display（该字段只在顶层汇总生成）。
export type FileSummary = Omit<CoverageSummary, 'percent_covered_display'>;

export type CoverageFile = {
  executed_lines: number[];
  missing_lines: number[];
  summary: FileSummary;
};

export type CoverageSnapshot = {
  meta: { software: string; version: string; timestamp: string; branch_coverage: boolean };
  files: Record<string, CoverageFile>;
  summary: CoverageSummary;
};

export type CoverageResponse =
  | { enabled: false }
  | { enabled: true; coverage: CoverageSnapshot };

export type CoverageFileDetail = {
  path: string;
  executed_lines: number[];
  missing_lines: number[];
  source: Record<string, string>;
};

export function getRuntimeCoverage() {
  return request<CoverageResponse>('GET', '/runtime-coverage');
}

export function getRuntimeCoverageFile(path: string) {
  return request<CoverageFileDetail>(
    'GET',
    `/runtime-coverage/file?path=${encodeURIComponent(path)}`,
  );
}

export function resetRuntimeCoverageFile(path: string) {
  return request<{ ok: boolean }>(
    'DELETE',
    `/runtime-coverage/file?path=${encodeURIComponent(path)}`,
  );
}
