# AI workbench service manager: redis (:6379) + sandbox (WSL docker.sock tcp 转发) + backend (uvicorn :18080) + frontend (Vite :5173) + mcp (obs-tools SSE :18099)
# Usage:
#   scripts/service.ps1 start   [backend|frontend|mcp|redis|sandbox|all]   (default all)
#   scripts/service.ps1 stop    [backend|frontend|mcp|redis|sandbox|all]
#   scripts/service.ps1 restart [backend|frontend|mcp|redis|sandbox|all]
#   scripts/service.ps1 coverage-start   backend   以 slipcover 包裹启动后端，采集真实运行覆盖率
#   scripts/service.ps1 coverage-stop    backend   置停止标志让后端进程内优雅退出并落盘覆盖率
#   scripts/service.ps1 coverage-report  backend [文件]  打印覆盖率；带文件则显示逐行覆盖明细（落盘数据）
#   scripts/service.ps1 coverage-live    backend [文件]  实时查询；带文件则显示逐行覆盖明细（+覆盖/-未覆盖）
#   sandbox 仅在 SANDBOX_EXECUTOR=docker（默认）时启动转发；local 执行器自动跳过。
#   redis 跑在 WSL 的 Docker 容器（agent-studio-redis）里，启停走 docker，非 Windows 进程。
param(
  [Parameter(Position = 0, Mandatory = $true)]
  [ValidateSet('start', 'stop', 'restart', 'coverage-start', 'coverage-stop', 'coverage-report', 'coverage-live')]
  [string]$Action,

  [Parameter(Position = 1)]
  [ValidateSet('backend', 'frontend', 'mcp', 'redis', 'sandbox', 'all')]
  [string]$Target = 'all',

  [Parameter(Position = 2)]
  [string]$Detail = ''
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Logs = Join-Path $Root "logs"
# PID 在 logs/<name>.pid；日志由各自 logger 覆盖写入 logs/<name>.log
New-Item -ItemType Directory -Force -Path $Logs | Out-Null

function Stop-Tree([int]$ProcessId) {
  # taskkill 对已退出的子进程会写 stderr；ErrorActionPreference=Stop 下会中断脚本，
  # 这里临时降级为 Continue：杀活进程才是目的，stderr 噪音不阻塞启停流程
  $prev = $ErrorActionPreference
  $ErrorActionPreference = 'Continue'
  & taskkill.exe /PID $ProcessId /T /F 2>$null | Out-Null
  $ErrorActionPreference = $prev
}

function Get-PortOwner([int]$Port) {
  return Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
}

# 读 .env 中 SANDBOX_EXECUTOR：未配置视为 docker（与 config.py 默认值一致）。
function Get-SandboxExecutor() {
  $EnvFile = Join-Path $Root "backend\.env"
  if (Test-Path $EnvFile) {
    $line = Get-Content $EnvFile | Where-Object { $_ -match '^\s*SANDBOX_EXECUTOR\s*=' } | Select-Object -Last 1
    if ($line -and $line -match '^\s*SANDBOX_EXECUTOR\s*=\s*"?([^"\s]+)"?') {
      return $matches[1].ToLowerInvariant()
    }
  }
  return 'docker'
}

# 沙箱转发：socat 跑在 WSL 内把 docker.sock 转给 tcp 2375（供 SANDBOX_DOCKER_HOST 连接）。
# 启停逻辑在 scripts/sandbox-proxy.sh（WSL 内执行），PowerShell 只调用脚本，规避 Windows→WSL 的引号/转义问题。
function Get-SandboxProxyScript() {
  # Windows 路径 D:\... → WSL 路径 /mnt/d/...
  $drive = $Root.Substring(0, 1).ToLowerInvariant()
  $rest = $Root.Substring(2).Replace('\', '/')
  return "/mnt/$drive$rest/scripts/sandbox-proxy.sh"
}

function Start-Sandbox() {
  $executor = Get-SandboxExecutor
  if ($executor -ne 'docker') {
    Write-Host "sandbox skipped: SANDBOX_EXECUTOR=$executor (仅 docker 执行器需要转发服务)"
    return
  }
  $script = Get-SandboxProxyScript
  $out = (& wsl.exe -e sh $script start 2>&1 | Out-String).Trim()
  Write-Host $out
  if ($LASTEXITCODE -ne 0 -or $out -match 'ERROR') {
    Write-Error "sandbox start failed: $out"
  }
  # 兼容旧 pid 文件：新方案 pid 由 sh 脚本在 WSL 内维护，清理旧文件避免误导
  Remove-Item (Join-Path $Logs "sandbox.pid") -Force -ErrorAction SilentlyContinue
}

function Stop-One([string]$Name, [int]$Port) {
  $PidFile = Join-Path $Logs "$Name.pid"
  if (-not (Test-Path $PidFile)) {
    Write-Host "$Name PID file missing; try port $Port"
    $conn = Get-PortOwner $Port
    if ($null -eq $conn) {
      Write-Host "$Name not running"
      return
    }
    Stop-Tree -ProcessId ([int]$conn.OwningProcess)
    Write-Host "$Name stopped by port PID=$($conn.OwningProcess)"
    return
  }
  $oldPid = (Get-Content $PidFile -Raw).Trim()
  if ($oldPid -and (Get-Process -Id $oldPid -ErrorAction SilentlyContinue)) {
    Stop-Tree -ProcessId ([int]$oldPid)
    Write-Host "$Name stopped PID=$oldPid"
  } else {
    Write-Host "$Name PID=$oldPid not found"
    $conn = Get-PortOwner $Port
    if ($null -ne $conn) {
      Stop-Tree -ProcessId ([int]$conn.OwningProcess)
      Write-Host "$Name stopped by port PID=$($conn.OwningProcess)"
    }
  }
  Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
}

function Start-One([string]$Name) {
  switch ($Name) {
    'backend' {
      $Port = 18080
      $WorkDir = Join-Path $Root "backend"
      $Uvicorn = Join-Path $WorkDir ".venv\Scripts\uvicorn.exe"
      if (-not (Test-Path $Uvicorn)) {
        Write-Error "backend missing .venv; run: uv sync (in backend/)"
      }
      $env:PYTHONUTF8 = "1"
      # 多 worker：架构已全量 Redis 化（帧总线/事件总线/锁/停止/共享状态/通知），
      # 代码层面多 worker 安全。但 Windows 上 uvicorn 的多进程 supervisor 用
      # SO_REUSEPORT 共享监听 socket，Windows 不支持 → 第二个 worker 起不来
      # （OSError WinError 10022），故本地默认单 worker（不传 --workers）。
      # 真正的多 worker 部署放 Linux：设 UVICORN_WORKERS=N 即启用。
      $Workers = $env:UVICORN_WORKERS
      $WorkersArg = ""
      if ($Workers -and ([int]$Workers -gt 1)) {
        $WorkersArg = " --workers $Workers"
      }
      $Arg = "/c `"`"$Uvicorn`" app.main:app --host 127.0.0.1 --port 18080 --log-level info$WorkersArg`""
    }
    'frontend' {
      $Port = 5173
      $WorkDir = Join-Path $Root "web"
      if (-not (Test-Path (Join-Path $WorkDir "node_modules"))) {
        Write-Error "frontend missing node_modules; run: npm install (in web/)"
      }
      $Npm = (Get-Command npm.cmd -ErrorAction Stop).Source
      $Arg = "/c `"`"$Npm`" run dev`""
    }
    'mcp' {
      # 可观测 MCP（obs-tools）：SSE :18099，日志重定向到 logs/mcp.log
      $Port = 18099
      $WorkDir = Join-Path $Root "scripts\mcp-obs"
      $Python = Join-Path $Root "backend\.venv\Scripts\python.exe"
      if (-not (Test-Path $Python)) {
        Write-Error "mcp missing backend/.venv; run: uv sync (in backend/)"
      }
      $env:PYTHONUTF8 = "1"
      $LogFile = Join-Path $Logs "mcp.log"
      $Arg = "/c `"`"$Python`" server.py > `"$LogFile`" 2>&1`""
    }
    'redis' {
      # Redis 强依赖：用户自备的 Windows Redis，绑定 127.0.0.1:6379，日志重定向到 logs/redis.log
      $Port = 6379
      $WorkDir = "C:\Users\admin\Downloads\Redis-x64-5.0.14.1"
      $Server = Join-Path $WorkDir "redis-server.exe"
      if (-not (Test-Path $Server)) {
        Write-Error "redis-server.exe not found at $Server; 请自备 Redis 并修改 service.ps1 的 Redis 路径"
      }
      $LogFile = Join-Path $Logs "redis.log"
      $Arg = "/c `"`"$Server`" `"$WorkDir\redis.windows.conf`" --port 6379 --bind 127.0.0.1 > `"$LogFile`" 2>&1`""
    }
  }

  $PidFile = Join-Path $Logs "$Name.pid"
  if (Test-Path $PidFile) {
    $oldPid = (Get-Content $PidFile -Raw).Trim()
    if ($oldPid -and (Get-Process -Id $oldPid -ErrorAction SilentlyContinue)) {
      Write-Error "$Name already running PID=$oldPid; run scripts/service.ps1 stop $Name first"
    }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
  }
  # 端口被脚本外实例占用也要拦：Vite 撞端口会静默换端口
  $conn = Get-PortOwner $Port
  if ($null -ne $conn) {
    Write-Error "$Name port $Port already in use PID=$($conn.OwningProcess); run scripts/service.ps1 stop $Name first"
  }

  $proc = Start-Process -FilePath "cmd.exe" `
    -ArgumentList $Arg `
    -WorkingDirectory $WorkDir `
    -PassThru `
    -WindowStyle Hidden
  Set-Content -Path $PidFile -Value $proc.Id -NoNewline
  Write-Host "$Name started PID=$($proc.Id) http://127.0.0.1:$Port"
  Write-Host "log=$Logs\$Name.log (logger overwrite)"
}

# ---------- 运行时覆盖率（slipcover）：原 start/stop 不变，新增独立命令 ----------
# Windows 下外部信号无法触发 slipcover 的 atexit，故用 scripts/coverage_runner.py
# 进程内轮询 stop flag 置 uvicorn.should_exit，保证退出时覆盖率落盘。
$CoverageJson = Join-Path $Logs "coverage.json"

function Test-PortFree([int]$Port) {
  return $null -eq (Get-PortOwner $Port)
}

function Start-Coverage() {
  $Port = if ($env:COVERAGE_PORT) { [int]$env:COVERAGE_PORT } else { 18080 }
  if (-not (Test-PortFree $Port)) {
    Write-Error "backend port $Port already in use; 先 scripts/service.ps1 stop backend"
  }
  $WorkDir = Join-Path $Root "backend"
  $Python = Join-Path $WorkDir ".venv\Scripts\python.exe"
  if (-not (Test-Path $Python)) {
    Write-Error "backend missing .venv; run: uv sync (in backend/)"
  }
  $Runner = Join-Path $Root "scripts\coverage_runner.py"
  $PidFile = Join-Path $Logs "backend.pid"
  $StopFlag = Join-Path $Logs "coverage.stop.flag"
  Remove-Item $StopFlag -Force -ErrorAction SilentlyContinue
  # coverage.json 同时是累计基线：不删除，重启时注入历史、停止时合并写回

  $env:PYTHONUTF8 = "1"
  $env:COVERAGE_STOP_FLAG = $StopFlag
  $env:COVERAGE_PORT = "$Port"
  $env:COVERAGE_HTTP_PORT = if ($env:COVERAGE_HTTP_PORT) { $env:COVERAGE_HTTP_PORT } else { "18085" }
  $env:COVERAGE_OUT = $CoverageJson
  $env:COVERAGE_HISTORY = $CoverageJson
  $Arg = "/c `"`"$Python`" `"$Runner`"`""
  $proc = Start-Process -FilePath "cmd.exe" `
    -ArgumentList $Arg `
    -WorkingDirectory $WorkDir `
    -PassThru `
    -WindowStyle Hidden
  Set-Content -Path $PidFile -Value $proc.Id -NoNewline
  Write-Host "backend(coverage) started PID=$($proc.Id) http://127.0.0.1:$Port"
  Write-Host "coverage=$CoverageJson  stop: scripts/service.ps1 coverage-stop backend"
}

function Stop-Coverage() {
  $PidFile = Join-Path $Logs "backend.pid"
  $StopFlag = Join-Path $Logs "coverage.stop.flag"
  if (-not (Test-Path $PidFile)) {
    Write-Host "backend(coverage) PID file missing; nothing to stop"
    return
  }
  $oldPid = (Get-Content $PidFile -Raw).Trim()
  if (-not ($oldPid -and (Get-Process -Id $oldPid -ErrorAction SilentlyContinue))) {
    Write-Host "backend(coverage) PID=$oldPid not running"
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    return
  }
  # 置标志 → runner 线程置 should_exit → uvicorn 正常返回 → slipcover atexit 落盘
  Set-Content -Path $StopFlag -Value "1" -NoNewline
  $deadline = (Get-Date).AddSeconds(20)
  while ((Get-Date) -lt $deadline) {
    if (-not (Get-Process -Id $oldPid -ErrorAction SilentlyContinue)) { break }
    Start-Sleep -Milliseconds 300
  }
  if (Get-Process -Id $oldPid -ErrorAction SilentlyContinue) {
    Write-Warning "backend(coverage) 20s 未退出，强制结束（覆盖率可能未落盘）"
    Stop-Tree -ProcessId ([int]$oldPid)
  }
  Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
  Remove-Item $StopFlag -Force -ErrorAction SilentlyContinue
  if (Test-Path $CoverageJson) {
    Write-Host "coverage saved: $CoverageJson"
  } else {
    Write-Warning "coverage.json 未生成，检查 logs/backend.log"
  }
}

function Show-CoverageReport([string]$Detail, [string]$SourceRoot) {
  if (-not (Test-Path $CoverageJson)) {
    Write-Error "coverage.json 不存在；先 coverage-start → 操作 → coverage-stop"
  }
  $Python = Join-Path $Root "backend\.venv\Scripts\python.exe"
  $env:PYTHONUTF8 = "1"
  $env:PYTHONIOENCODING = "utf-8"
  [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
  $Code = @'
import json, sys, os
d = json.load(open(sys.argv[1], encoding="utf-8"))
detail = sys.argv[2] if len(sys.argv) > 2 else ""
source_root = sys.argv[3] if len(sys.argv) > 3 else ""
s = d['summary']
def show_detail(name, v):
    src = None
    p = os.path.join(source_root, name.replace("/", os.sep))
    if os.path.exists(p):
        src = open(p, encoding="utf-8", errors="replace").read().splitlines()
    covered = set(v['executed_lines']); missing = set(v['missing_lines'])
    print(f"== {name}: {len(covered)} covered / {len(covered)+len(missing)} lines ==")
    for n in sorted(covered | missing):
        mark = "+" if n in covered else "-"
        text = src[n-1].strip()[:90] if src and n <= len(src) else ""
        print(f"{mark} {n:>4} | {text}")
if detail:
    hits = [(n, v) for n, v in d['files'].items() if detail.replace("/", os.sep) in n.replace("/", os.sep)]
    if not hits:
        print(f"no file matches: {detail}")
    for n, v in hits:
        show_detail(n, v)
else:
    print(f"total: {s['covered_lines']} covered / {s['covered_lines'] + s['missing_lines']} lines  ({s['percent_covered_display']}%)")
    print(f"{'file':<55} {'covered':>7} {'missing':>7} {'rate':>8}")
    for name, v in sorted(d['files'].items(), key=lambda kv: -kv[1]['summary']['percent_covered']):
        x = v['summary']
        print(f"{name:<55} {x['covered_lines']:>7} {x['missing_lines']:>7} {x['percent_covered']:>7.1f}%")
'@
  if ($Detail) { $Code | & $Python - $CoverageJson $Detail $SourceRoot } else { $Code | & $Python - $CoverageJson }
}

function Show-LiveCoverage([string]$Detail, [string]$SourceRoot) {
  $HttpPort = if ($env:COVERAGE_HTTP_PORT) { $env:COVERAGE_HTTP_PORT } else { "18085" }
  $Python = Join-Path $Root "backend\.venv\Scripts\python.exe"
  $env:PYTHONUTF8 = "1"
  $env:PYTHONIOENCODING = "utf-8"
  [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
  $Code = @'
import json, sys, urllib.request
d = json.load(urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/", timeout=10))
detail = sys.argv[2] if len(sys.argv) > 2 else ""
source_root = sys.argv[3] if len(sys.argv) > 3 else ""
s = d['summary']
def show_detail(name, v):
    import os
    src = None
    p = os.path.join(source_root, name.replace("/", os.sep))
    if os.path.exists(p):
        src = open(p, encoding="utf-8", errors="replace").read().splitlines()
    covered = set(v['executed_lines']); missing = set(v['missing_lines'])
    all_lines = sorted(covered | missing)
    print(f"== {name}: {len(covered)} covered / {len(covered)+len(missing)} lines ==")
    for n in all_lines:
        mark = "+" if n in covered else "-"
        text = src[n-1].strip()[:90] if src and n <= len(src) else ""
        print(f"{mark} {n:>4} | {text}")

if detail:
    hits = [(n, v) for n, v in d['files'].items() if detail.replace("/", "\\") in n.replace("/", "\\")]
    if not hits:
        print(f"no file matches: {detail}")
    for n, v in hits:
        show_detail(n, v)
else:
    print(f"LIVE total: {s['covered_lines']} covered / {s['covered_lines'] + s['missing_lines']} lines  ({s['percent_covered_display']}%)")
    print(f"{'file':<55} {'covered':>7} {'missing':>7} {'rate':>8}")
    for name, v in sorted(d['files'].items(), key=lambda kv: -kv[1]['summary']['percent_covered']):
        x = v['summary']
        print(f"{name:<55} {x['covered_lines']:>7} {x['missing_lines']:>7} {x['percent_covered']:>7.1f}%")
'@
  if ($Detail) { $Code | & $Python - $HttpPort $Detail $SourceRoot } else { $Code | & $Python - $HttpPort }
}

function Stop-Sandbox() {
  $script = Get-SandboxProxyScript
  $out = (& wsl.exe -e sh $script stop 2>&1 | Out-String).Trim()
  Write-Host $out
  Remove-Item (Join-Path $Logs "sandbox.pid") -Force -ErrorAction SilentlyContinue
}

# Redis 跑在 WSL 的 Docker 容器里（agent-studio-redis），端口 6379 由 docker-proxy 映射。
# 不能按 Windows 端口停（会杀掉 docker-proxy 导致转发中断），与 sandbox 一样走 WSL 专用启停。
$RedisContainer = "agent-studio-redis"

function Get-RedisRunning() {
  $state = (& wsl.exe -e sh -c "docker inspect -f '{{.State.Running}}' $RedisContainer 2>/dev/null" 2>&1 | Out-String).Trim()
  return $state -eq 'true'
}

function Start-Redis() {
  if (Get-RedisRunning) {
    Write-Host "redis container $RedisContainer already running"
    return
  }
  $out = (& wsl.exe -e sh -c "docker start $RedisContainer" 2>&1 | Out-String).Trim()
  Write-Host $out
  if ($LASTEXITCODE -ne 0) { Write-Error "redis start failed: $out" }
}

function Stop-Redis() {
  if (-not (Get-RedisRunning)) {
    Write-Host "redis container $RedisContainer not running"
    return
  }
  $out = (& wsl.exe -e sh -c "docker stop $RedisContainer" 2>&1 | Out-String).Trim()
  Write-Host $out
  if ($LASTEXITCODE -ne 0) { Write-Error "redis stop failed: $out" }
}

$ports = @{ backend = 18080; frontend = 5173; mcp = 18099; redis = 6379; sandbox = 0 }
$names = if ($Target -eq 'all') { @('redis', 'sandbox', 'backend', 'frontend', 'mcp') } else { @($Target) }

foreach ($name in $names) {
  # 运行时覆盖率命令只对 backend 有意义，集中在此处理
  if ($Action -like 'coverage-*') {
    if ($Target -ne 'all' -and $name -ne 'backend') { continue }
    switch ($Action) {
      'coverage-start' { Start-Coverage }
      'coverage-stop' { Stop-Coverage }
      'coverage-report' { Show-CoverageReport -Detail $Detail -SourceRoot (Join-Path $Root 'backend') }
      'coverage-live' { Show-LiveCoverage -Detail $Detail -SourceRoot (Join-Path $Root 'backend') }
    }
    continue
  }
  # sandbox 进程在 WSL 内、不按 Windows 端口管理，走专用启停并跳过通用端口检查
  if ($name -eq 'sandbox') {
    switch ($Action) {
      'start' { Start-Sandbox }
      'stop' { Stop-Sandbox }
      'restart' { Stop-Sandbox; Start-Sleep -Seconds 1; Start-Sandbox }
    }
    continue
  }
  # Redis 是 WSL Docker 容器，同样不按 Windows 端口管理
  if ($name -eq 'redis') {
    switch ($Action) {
      'start' { Start-Redis }
      'stop' { Stop-Redis }
      'restart' { Stop-Redis; Start-Sleep -Seconds 1; Start-Redis }
    }
    continue
  }
  switch ($Action) {
    'start' { Start-One $name }
    'stop' { Stop-One $name $ports[$name] }
    'restart' {
      Stop-One $name $ports[$name]
      Start-Sleep -Seconds 1
      Start-One $name
    }
  }
}
