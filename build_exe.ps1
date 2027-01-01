# BiliNote Mini 一键打包脚本（Windows / PowerShell）
#
# 用法：
#   .\build_exe.ps1                 # 完整打包（窗口版，无黑色控制台；含 ffmpeg / deno）
#   .\build_exe.ps1 -Console        # 调试版：保留控制台窗口，方便看实时日志
#   .\build_exe.ps1 -SkipExtras     # 不附带 ffmpeg / deno，体积更小
#   .\build_exe.ps1 -Zip            # 打包后额外压成 zip，便于分发
#
# 产物：..\BiliNoteMini\BiliNoteMini.exe（与 source\ 并列的免安装运行版）

param(
    [switch]$SkipExtras,
    [switch]$Zip,
    [switch]$Console
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

if ($Console) { $env:BILINOTE_CONSOLE = "1" } else { $env:BILINOTE_CONSOLE = "0" }

$VenvPython = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    throw "未找到 .venv，请先在项目根目录执行：uv sync"
}

# 1. 确保 PyInstaller 已安装到项目虚拟环境
& $VenvPython -c "import PyInstaller" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "[1/4] 安装 PyInstaller 到 .venv ..." -ForegroundColor Cyan
    uv pip install --python $VenvPython pyinstaller
} else {
    Write-Host "[1/4] PyInstaller 已就绪" -ForegroundColor Cyan
}

# 2. 打包到暂存目录，再只覆盖程序文件（绝不触碰 ..\BiliNoteMini 下的 work\ 与 .env）
$ParentDir = Split-Path $Root -Parent
$DistDir = Join-Path $ParentDir "BiliNoteMini"
$StagingDir = Join-Path $Root "build\dist_staging"
$Staged = Join-Path $StagingDir "BiliNoteMini"

# 前置检查：dist 里的 BiliNoteMini.exe 正在运行则直接拒绝打包，避免文件锁定与数据库损坏
$Running = @(Get-CimInstance Win32_Process -Filter "Name = 'BiliNoteMini.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.ExecutablePath -and ($_.ExecutablePath -ieq (Join-Path $DistDir "BiliNoteMini.exe")) })
if ($Running.Count -gt 0) {
    throw "..\BiliNoteMini\BiliNoteMini.exe 正在运行（PID: $($Running.ProcessId -join ', ')），请先在网页右上角点「退出」停止它，再重新打包。"
}

if (Test-Path $StagingDir) {
    Remove-Item -LiteralPath $StagingDir -Recurse -Force -ErrorAction SilentlyContinue
}

$Mode = if ($Console) { "控制台调试版" } else { "窗口版（无控制台）" }
Write-Host "[2/4] PyInstaller 打包中（$Mode，首次约需 2-5 分钟）..." -ForegroundColor Cyan
# OpenBLAS（numpy 自带）在多线程构建机上会按 CPU 核数预分配内存，内存紧张时直接 "Memory allocation failed"
# 导致 PyInstaller 隔离子进程退出；限制 BLAS 线程数即可避免打包阶段的偶发失败。
$env:OPENBLAS_NUM_THREADS = "1"
$env:OMP_NUM_THREADS = "1"
& $VenvPython -m PyInstaller --noconfirm --clean --distpath $StagingDir bilinote.spec
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller 打包失败"
}
if (-not (Test-Path $Staged)) {
    throw "未找到暂存打包产物：$Staged"
}

# 只镜像 _internal 并替换 BiliNoteMini.exe：work\（数据库/音频/截图）、.env、tasks 全部原样保留
Write-Host "    写入 ..\BiliNoteMini（保留 work\ 与 .env）..." -ForegroundColor Yellow
robocopy (Join-Path $Staged "_internal") (Join-Path $DistDir "_internal") /MIR /NFL /NDL /NJH /NJS /NP /R:2 /W:1 | Out-Null
if ($LASTEXITCODE -ge 8) { throw "写入 _internal 失败（robocopy exit=$LASTEXITCODE）" }
$global:LASTEXITCODE = 0
Copy-Item -LiteralPath (Join-Path $Staged "BiliNoteMini.exe") -Destination (Join-Path $DistDir "BiliNoteMini.exe") -Force
Remove-Item -LiteralPath $StagingDir -Recurse -Force -ErrorAction SilentlyContinue

if (-not (Test-Path $DistDir)) {
    throw "未找到打包产物：$DistDir"
}

# 3. 附带外部二进制：ffmpeg / ffprobe（截图功能）与 deno（YouTube 解析）
$BinDir = Join-Path $DistDir "bin"
if (-not $SkipExtras) {
    Write-Host "[3/4] 复制 ffmpeg / ffprobe / deno 到 bin\ ..." -ForegroundColor Cyan
    New-Item -ItemType Directory -Force -Path $BinDir | Out-Null

    foreach ($tool in @("ffmpeg", "ffprobe")) {
        $cmd = Get-Command $tool -ErrorAction SilentlyContinue
        if ($cmd) {
            $src = $cmd.Source
            if (Test-Path $src) {
                Copy-Item -LiteralPath $src -Destination (Join-Path $BinDir "$tool.exe") -Force
                Write-Host "    + $tool.exe"
            }
        } else {
            Write-Warning "未在 PATH 中找到 $tool，跳过（截图功能将不可用）"
        }
    }

    $Deno = Join-Path $Root ".venv\Scripts\deno.exe"
    if (Test-Path $Deno) {
        Copy-Item -LiteralPath $Deno -Destination (Join-Path $BinDir "deno.exe") -Force
        Write-Host "    + deno.exe"
    } else {
        Write-Warning "未找到 .venv\Scripts\deno.exe，跳过（YouTube 解析可能受影响）"
    }
} else {
    Write-Host "[3/4] 已跳过 ffmpeg / deno（-SkipExtras）" -ForegroundColor Yellow
}

# 4. 可选压缩
if ($Zip) {
    Write-Host "[4/4] 压缩为 zip ..." -ForegroundColor Cyan
    $ZipPath = Join-Path $ParentDir "BiliNoteMini-win64.zip"
    if (Test-Path $ZipPath) { Remove-Item -LiteralPath $ZipPath -Force }
    Compress-Archive -Path $DistDir -DestinationPath $ZipPath
    Write-Host "    -> $ZipPath"
} else {
    Write-Host "[4/4] 跳过压缩（可加 -Zip）" -ForegroundColor Yellow
}

$SizeMB = [math]::Round((Get-ChildItem $DistDir -Recurse -File | Measure-Object -Property Length -Sum).Sum / 1MB)
Write-Host ""
Write-Host "打包完成：$DistDir\BiliNoteMini.exe（$Mode，约 $SizeMB MB）" -ForegroundColor Green
if ($Console) {
    Write-Host "调试版保留控制台窗口；分发请用默认的窗口版（重新执行 .\build_exe.ps1 不加 -Console）。"
} else {
    Write-Host "窗口版无控制台：日志在 work\server.log，停止服务用网页右上角「退出」按钮。"
}
Write-Host "分发时整个 BiliNoteMini 文件夹一起压缩即可；首次使用请在 exe 同级目录放一个 .env（可复制 .env_example 改名）。"
