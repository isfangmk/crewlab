// 导出打印视图：PDF = 浏览器「打印 → 另存为 PDF」（.report-print-area 复用
// index.css 里 HLD-014 的 @media print 白底文档样式）。服务端不渲染 PDF：
// Windows 部署装不动 weasyprint 类依赖，中文嵌字体也复杂，打印链路零依赖且可靠。
import { useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Printer } from 'lucide-react';
import { exportSession } from '@/api/chat';
import { ErrorBanner, PageHeader, RowAction } from '@/components/ui';
import { useI18n } from '@/i18n/locale';
import { errorText } from '@/lib/errors';

export default function ExportPrintPage() {
  const { id = '' } = useParams<{ id: string }>();
  const { tr } = useI18n();
  const [markdown, setMarkdown] = useState('');
  const [err, setErr] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const md = await exportSession(id, 'markdown');
        if (!cancelled) setMarkdown(md);
      } catch (e) {
        if (!cancelled) setErr(errorText(e));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [id]);

  return (
    <main className="flex flex-1 flex-col overflow-hidden">
      <PageHeader
        title={tr('会话导出（打印）', 'Session export (print)')}
        subtitle={tr(
          '打印对话框里选「另存为 PDF」即可导出 PDF',
          'In the print dialog choose "Save as PDF" to export a PDF',
        )}
        actions={
          <RowAction icon={Printer} onClick={() => window.print()}>
            {tr('打印 / 另存为 PDF', 'Print / Save as PDF')}
          </RowAction>
        }
      />
      <div className="flex-1 overflow-y-auto px-6 py-6">
        {err && <ErrorBanner>{err}</ErrorBanner>}
        {loading ? (
          <div className="text-center text-sm text-zinc-500">{tr('加载中…', 'Loading…')}</div>
        ) : (
          <div className="report-print-area mx-auto w-full max-w-3xl px-8 py-8">
            <div className="md-body text-zinc-100">
              <ReactMarkdown remarkPlugins={[remarkGfm]}>{markdown}</ReactMarkdown>
            </div>
          </div>
        )}
      </div>
    </main>
  );
}
