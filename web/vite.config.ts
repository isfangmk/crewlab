import { createLogger, defineConfig, type Logger } from 'vite';
import react from '@vitejs/plugin-react';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const logFile = path.resolve(__dirname, '../logs/frontend.log');

/** 每次启动覆盖写入 logs/frontend.log，同时保留终端输出。 */
function createFileLogger(): Logger {
  fs.mkdirSync(path.dirname(logFile), { recursive: true });
  fs.writeFileSync(logFile, '', 'utf8');
  const sink = fs.createWriteStream(logFile, { flags: 'a', encoding: 'utf8' });
  const base = createLogger();
  const write = (type: string, msg: string) => {
    sink.write(`[${type}] ${msg}\n`);
  };
  return {
    ...base,
    info(msg, options) {
      base.info(msg, options);
      write('info', msg);
    },
    warn(msg, options) {
      base.warn(msg, options);
      write('warn', msg);
    },
    warnOnce(msg, options) {
      base.warnOnce(msg, options);
      write('warn', msg);
    },
    error(msg, options) {
      base.error(msg, options);
      write('error', msg);
    },
  };
}

export default defineConfig({
  plugins: [react()],
  customLogger: createFileLogger(),
  base: '/',
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  build: {
    target: 'es2020',
    outDir: 'dist',
    sourcemap: false,
    // 动态导入的静态依赖默认也会被预加载；按文件名过滤，避免首屏提前加载非必要分包。
    modulePreload: {
      resolveDependencies(_filename, deps) {
        return deps.filter((dep) => !dep.includes('vendor-echarts'));
      },
    },
    rollupOptions: {
      output: {
        // 仅拆分真正沉重的动态依赖，避免进入主包；其余依赖保持默认分包，由 Vite 处理初始化顺序。
        manualChunks(id) {
          if (!id.includes('node_modules')) return undefined;
          if (id.includes('echarts') || id.includes('zrender')) {
            return 'vendor-echarts';
          }
          return undefined;
        },
      },
    },
  },
  server: {
    // 显式绑 IPv4，避免只听 ::1 导致 http://127.0.0.1:5173 连不上
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:18080',
        changeOrigin: true,
        // SSE 长连接：禁止代理超时掐断流
        timeout: 0,
        proxyTimeout: 0,
      },
    },
  },
});
