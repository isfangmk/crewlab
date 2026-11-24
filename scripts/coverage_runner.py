"""slipcover 库模式启动器：实时导出覆盖率 + 收到 stop flag 时优雅退出落盘。

与 CLI 包裹（仅退出时输出一次）不同，这里持有 Slipcover 实例，
通过独立 HTTP 端点按需返回快照，实现运行时实时统计。
Windows 下外部信号无法触发 atexit，故仍用进程内轮询 stop flag 置
uvicorn.should_exit，保证退出时最终覆盖率落盘。
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import slipcover as sc
import uvicorn

# runner 位于 scripts/，须把 backend/ 加入 sys.path 才能 import app
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))


def main() -> None:
    stop_flag = os.environ.get("COVERAGE_STOP_FLAG", "")
    port = int(os.environ.get("COVERAGE_PORT", "18080"))
    http_port = int(os.environ.get("COVERAGE_HTTP_PORT", "18085"))
    out = os.environ.get("COVERAGE_OUT", "")

    source_dir = str((Path(__file__).resolve().parent.parent / "backend" / "app"))
    file_matcher = sc.FileMatcher(sources=[source_dir])
    sci = sc.Slipcover(source=[source_dir])
    # uvicorn 用 spec_from_file_location 动态加载时也要插桩（CLI 同款）
    sc.wrap_spec_from_file_location(sci, file_matcher)

    # 单例注册给 app 的 /api/v1/runtime-coverage 路由读取（同进程，无 HTTP 代理）
    from app.services import runtime_coverage as rc

    history = os.environ.get("COVERAGE_HISTORY", "")
    rc.set_instrumenter(sci, source_dir, history)

    class CoverageHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = json.dumps(rc.snapshot(), ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            pass

    http = ThreadingHTTPServer(("127.0.0.1", http_port), CoverageHandler)
    threading.Thread(target=http.serve_forever, daemon=True).start()

    config = uvicorn.Config("app.main:app", host="127.0.0.1", port=port, log_level="info")
    server = uvicorn.Server(config)

    def wait_for_stop() -> None:
        while not stop_flag or not os.path.exists(stop_flag):
            time.sleep(0.2)
        server.should_exit = True

    threading.Thread(target=wait_for_stop, daemon=True).start()

    with sc.ImportManager(sci, file_matcher):
        server.run()

    http.shutdown()
    if out:
        if history:
            rc.merge_and_save(history)
        else:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(sci.get_coverage(), f, ensure_ascii=False)


if __name__ == "__main__":
    main()
