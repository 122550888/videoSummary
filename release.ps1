# BiliNote Mini 一键灰度发布脚本（Windows / PowerShell）
#
# 做什么：升版本 -> 优雅停止旧 exe -> 重新打包 -> 生成不含 work\ 与 .env 的干净 zip
#         -> 写 releases\manifest.json（版本 / SHA256 / 时间）
#
# 用法：
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\release.ps1
#       # 自动把补丁号 +1（1.0.0 -> 1.0.1），重打包并产出灰度包
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\release.ps1 -Version 1.1.0
#       # 指定版本号
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\release.ps1 -NoBump
#       # 不升版本，只重打当前版本（适合修了构建/前端后重推同一灰度号）
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\release.ps1 -PushTo "D:\灰度分发"
#       # 打完后顺手把 zip 复制到灰度共享目录
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\release.ps1 -Check
#       # 只检查：源码版本 / 本地 exe 属性版本 / 运行中服务版本 / 最新灰度包版本

param(
    [string]$Version = "",
    [switch]$NoBump,
    [switch]$Check,
    [string]$PushTo = ""
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

$VerFile   = Join-Path $Root "app\version.py"
$PyProject = Join-Path $Root "pyproject.toml"
$DistDir   = Join-Path (Split-Path $Root -Parent) "BiliNoteMini"
$ExePath   = Join-Path $DistDir "BiliNoteMini.exe"
$StageRoot = Join-Path $Root "build\release_stage"
$Stage     = Join-Path $StageRoot "BiliNoteMini"
$ReleaseDir = Join-Path $Root "releases"
$Manifest  = Join-Path $ReleaseDir "manifest.json"

function Get-SourceVersion {
    $text = Get-Content -LiteralPath $VerFile -Raw -Encoding UTF8
    if ($text -match 'APP_VERSION\s*=\s*"([0-9]+\.[0-9]+\.[0-9]+)"') {
        return $Matches[1]
    }
    throw "无法从 app\version.py 解析 APP_VERSION"
}

function Set-SourceVersion([string]$v) {
    $text = Get-Content -LiteralPath $VerFile -Raw -Encoding UTF8
    $text = [regex]::Replace($text, '(APP_VERSION\s*=\s*")([0-9]+\.[0-9]+\.[0-9]+)(")', ('${1}' + $v + '${3}'))
    Set-Content -LiteralPath $VerFile -Value $text -Encoding UTF8 -NoNewline

    $toml = Get-Content -LiteralPath $PyProject -Raw -Encoding UTF8
    $toml = [regex]::Replace($toml, '(version\s*=\s*")([0-9]+\.[0-9]+\.[0-9]+)(")', ('${1}' + $v + '${3}'))
    Set-Content -LiteralPath $PyProject -Value $toml -Encoding UTF8 -NoNewline
}

function Next-PatchVersion([string]$v) {
    $parts = $v.Split(".")
    $parts[2] = [string]([int]$parts[2] + 1)
    return $parts -join "."
}

function Get-ExeProductVersion([string]$path) {
    if (-not (Test-Path $path)) { return "(不存在)" }
    $info = (Get-Item -LiteralPath $path).VersionInfo
    return $(if ($info.ProductVersion) { $info.ProductVersion } else { "(无版本资源)" })
}

function Get-RunningVersion {
    $opener = New-Object System.Net.WebClient
    $opener.Proxy = $null
    try {
        $json = $opener.DownloadString("http://127.0.0.1:8483/api/sys_health")
        $data = $json | ConvertFrom-Json
        return $(if ($data.version) { $data.version } else { "(旧版 exe，无 version 字段)" })
    } catch {
        return "(未运行)"
    } finally {
        $opener.Dispose()
    }
}

if ($Check) {
    $latest = "(无灰度包)"
    if (Test-Path $Manifest) {
        $m = Get-Content -LiteralPath $Manifest -Raw -Encoding UTF8 | ConvertFrom-Json
        $latest = "$($m.version)  ($($m.zip), $($m.built_at))"
    }
    Write-Host "源码版本        : $(Get-SourceVersion)"
    Write-Host "本地 exe 属性   : $(Get-ExeProductVersion $ExePath)"
    Write-Host "运行中服务版本  : $(Get-RunningVersion)"
    Write-Host "最新灰度包      : $latest"
    exit 0
}

# 1. 确定并写入版本号
if ($Version) {
    $newVer = $Version.Trim()
    if ($newVer -notmatch '^[0-9]+\.[0-9]+\.[0-9]+$') {
        throw "版本号须为 x.y.z 格式，例如 1.0.1"
    }
} elseif ($NoBump) {
    $newVer = Get-SourceVersion
} else {
    $newVer = Next-PatchVersion (Get-SourceVersion)
}
Write-Host "[1/4] 版本号：$newVer（同步 app\version.py + pyproject.toml）" -ForegroundColor Cyan
Set-SourceVersion $newVer

# 2. 优雅停止正在运行的旧 exe
$shutdownOk = $false
try {
    $opener = New-Object System.Net.WebClient
    $opener.Proxy = $null
    $null = $opener.UploadString("http://127.0.0.1:8483/api/sys_shutdown", "POST", "")
    $opener.Dispose()
    $shutdownOk = $true
} catch {}
if ($shutdownOk) {
    Write-Host "      已向运行中的 exe 发送退出请求，等待进程结束..." -ForegroundColor Yellow
    for ($i = 0; $i -lt 40; $i++) {
        $proc = @(Get-Process -Name "BiliNoteMini" -ErrorAction SilentlyContinue)
        if ($proc.Count -eq 0) { break }
        Start-Sleep -Milliseconds 500
    }
    # 极端情况下 uvicorn 已记录 shutdown complete，但窗口版进程未自行退出：
    # 数据库已正常关闭，可安全结束残留进程，避免灰度发布被卡住。
    $still = @(Get-CimInstance Win32_Process -Filter "Name = 'BiliNoteMini.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.ExecutablePath -and ($_.ExecutablePath -ieq $ExePath) })
    if ($still.Count -gt 0) {
        Write-Host "      服务已正常关闭但进程残留，强制结束 PID: $($still.ProcessId -join ', ')" -ForegroundColor Yellow
        $still | ForEach-Object { Stop-Process -Id $_.ProcessId -Confirm:$false -ErrorAction SilentlyContinue }
        Start-Sleep -Milliseconds 500
    }
}
$still = @(Get-CimInstance Win32_Process -Filter "Name = 'BiliNoteMini.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.ExecutablePath -and ($_.ExecutablePath -ieq $ExePath) })
if ($still.Count -gt 0) {
    throw "..\BiliNoteMini\BiliNoteMini.exe 仍在运行（PID: $($still.ProcessId -join ', ')），请先点网页右上角「退出」再重试。"
}

# 3. 调用 build_exe.ps1 重新打包（子进程 Bypass，避免本机执行策略拦截）
Write-Host "[2/4] 调用 build_exe.ps1 重新打包..." -ForegroundColor Cyan
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Root "build_exe.ps1")
if ($LASTEXITCODE -ne 0) { throw "打包失败（exit=$LASTEXITCODE）" }

$exeVer = Get-ExeProductVersion $ExePath
if ($exeVer -ne $newVer) {
    throw "版本校验失败：exe 属性版本为 $exeVer，期望 $newVer"
}
Write-Host "      校验通过：exe 文件属性版本 = $exeVer" -ForegroundColor Green

# 4. 生成干净的灰度分发包（只含程序文件，绝不带 work\ 与 .env）
Write-Host "[3/4] 生成灰度分发包（不含 work\ 与 .env）..." -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $ReleaseDir | Out-Null
if (Test-Path $StageRoot) { Remove-Item -LiteralPath $StageRoot -Recurse -Force -ErrorAction SilentlyContinue }
New-Item -ItemType Directory -Force -Path $Stage | Out-Null

$rc1 = robocopy $DistDir $Stage "BiliNoteMini.exe" ".env_example" /NFL /NDL /NJH /NJS /NP /R:2 /W:1
if ($LASTEXITCODE -ge 8) { throw "复制程序文件失败（robocopy exit=$LASTEXITCODE）" }
foreach ($sub in @("_internal", "bin")) {
    $src = Join-Path $DistDir $sub
    if (Test-Path $src) {
        $rc2 = robocopy $src (Join-Path $Stage $sub) /E /NFL /NDL /NJH /NJS /NP /R:2 /W:1
        if ($LASTEXITCODE -ge 8) { throw "复制 $sub 失败（robocopy exit=$LASTEXITCODE）" }
    }
}
$global:LASTEXITCODE = 0

$ZipPath = Join-Path $ReleaseDir "BiliNoteMini-v$newVer-win64.zip"
if (Test-Path $ZipPath) { Remove-Item -LiteralPath $ZipPath -Force }
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.IO.Compression.ZipFile]::CreateFromDirectory($StageRoot, $ZipPath, [System.IO.Compression.CompressionLevel]::Fastest, $false)
Remove-Item -LiteralPath $StageRoot -Recurse -Force -ErrorAction SilentlyContinue

$hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $ZipPath).Hash.ToLowerInvariant()
$size = [math]::Round((Get-Item -LiteralPath $ZipPath).Length / 1MB, 1)
[ordered]@{
    version  = $newVer
    built_at = (Get-Date).ToString("o")
    zip      = (Split-Path $ZipPath -Leaf)
    sha256   = $hash
    size_mb  = $size
} | ConvertTo-Json -Depth 3 | Set-Content -LiteralPath $Manifest -Encoding UTF8

Write-Host "[4/4] 灰度包已就绪：$ZipPath（$size MB）" -ForegroundColor Green
Write-Host "      SHA256: $hash" -ForegroundColor DarkGray

if ($PushTo) {
    if (-not (Test-Path $PushTo)) { New-Item -ItemType Directory -Force -Path $PushTo | Out-Null }
    Copy-Item -LiteralPath $ZipPath -Destination $PushTo -Force
    Write-Host "      已推送到灰度分发目录：$PushTo" -ForegroundColor Green
}

Write-Host ""
Write-Host "灰度发布流程：把上面的 zip 发给灰度用户 -> 解压覆盖旧程序（work\ 与 .env 保留）-> 用 .\release.ps1 -Check 核对版本号。"
Write-Host "确认无问题后扩大分发范围即可；下次执行 .\release.ps1 会自动升补丁号（$newVer -> $(Next-PatchVersion $newVer)）。"
