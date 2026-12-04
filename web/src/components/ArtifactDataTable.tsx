import { useI18n } from '@/i18n/locale';
import { TableCard } from '@/components/ui/TableCard';
import { TableHead } from '@/components/ui/TableHead';

type Props = {
  payload: unknown;
  className?: string;
};

type TableData = {
  columns: string[];
  rows: unknown[][];
};

function readTableData(payload: unknown): TableData {
  if (Array.isArray(payload)) {
    const columns = payload.length > 0 ? Object.keys(payload[0] as object) : [];
    return {
      columns,
      rows: payload.map((row) => columns.map((column) => (row as Record<string, unknown>)[column])),
    };
  }
  if (typeof payload === 'object' && payload !== null) {
    const value = payload as { columns?: unknown; rows?: unknown };
    if (Array.isArray(value.columns) && Array.isArray(value.rows)) {
      return { columns: value.columns.map(String), rows: value.rows as unknown[][] };
    }
  }
  return { columns: [], rows: [] };
}

/** 产出物动态表格：对话面板与分享页共用列解析、截断和滚动规则。 */
export function ArtifactDataTable({ payload, className }: Props) {
  const { tr } = useI18n();
  const { columns, rows } = readTableData(payload);
  if (columns.length === 0) {
    return <p className="text-[11px] text-zinc-500">{tr('表格数据为空。', 'No table data.')}</p>;
  }
  return (
    <TableCard className={className}>
      <table className="w-full min-w-max table-fixed text-[11px]" style={{ minWidth: `${Math.max(32, columns.length * 10)}rem` }}>
        <TableHead>
          <tr>
            {columns.map((column) => (
              <th key={column} scope="col" className="w-40 px-3 py-2 text-left font-medium">
                {column}
              </th>
            ))}
          </tr>
        </TableHead>
        <tbody className="divide-y divide-zinc-800/40">
          {rows.slice(0, 100).map((row, index) => (
            <tr key={index}>
              {columns.map((column, cellIndex) => (
                <td key={column} className="max-w-0 truncate px-3 py-2 text-zinc-300" title={String(row[cellIndex] ?? '')}>
                  {row[cellIndex] === null || row[cellIndex] === undefined ? '—' : String(row[cellIndex])}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length > 100 && (
        <p className="border-t border-zinc-800/60 px-3 py-2 text-[10px] text-zinc-500">
          {tr('仅展示前 100 行，完整数据请下载。', 'Showing the first 100 rows. Download for the full data.')}
        </p>
      )}
    </TableCard>
  );
}
