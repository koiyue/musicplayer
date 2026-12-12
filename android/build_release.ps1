﻿# 改版本号 + 打包 一条龙。
#
# 用法: powershell -ExecutionPolicy Bypass -File .\build_release.ps1
#   - 启动后提示输入版本号; 留空则按下面的规则自动 +1
#   - 版本号四段 a.b.c.d:
#       a(第1位) 无上限
#       b(第2位) 上限 10
#       c(第3位) 上限 10
#       d(第4位) 上限 99
#     各段从 0 开始计数, 末位进位: 99→0 进 c, 10→0 进 b, 10→0 进 a
#   - versionCode 每次构建固定 +1(保证覆盖安装)
#   - 改完直接调用 build_apk.ps1 打包
#
# 非交互用法(脚本/CI): powershell -File .\build_release.ps1 -Version 1.0.2.22
param([string]$Version = "")
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$gradleFile = Join-Path $here "app\build.gradle.kts"
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

if (-not (Test-Path $gradleFile)) {
    Write-Host "找不到 $gradleFile" -ForegroundColor Red
    exit 1
}
$text = [System.IO.File]::ReadAllText($gradleFile, [System.Text.Encoding]::UTF8)
$mCode = [regex]::Match($text, 'versionCode\s*=\s*(\d+)')
$mName = [regex]::Match($text, 'versionName\s*=\s*"([^"]+)"')
if (-not $mCode.Success -or -not $mName.Success) {
    Write-Host "没能从 build.gradle.kts 里读到 versionCode/versionName" -ForegroundColor Red
    exit 1
}
$curCode = [int]$mCode.Groups[1].Value
$curName = $mName.Groups[1].Value

# 按 a.b.c.d 规则计算下一个版本号
function Get-NextVersion([string]$v) {
    $p = @($v.Trim().Split('.'))
    while ($p.Count -lt 4) { $p += '0' }
    $a = [int]$p[0]; $b = [int]$p[1]; $c = [int]$p[2]; $d = [int]$p[3]
    $d++
    if ($d -gt 99) { $d = 0; $c++ }
    if ($c -gt 10) { $c = 0; $b++ }
    if ($b -gt 10) { $b = 0; $a++ }
    return "$a.$b.$c.$d"
}

$nextName = Get-NextVersion $curName
Write-Host ""
Write-Host "当前版本: $curName (versionCode $curCode)" -ForegroundColor Cyan
$entered = $Version
if ([string]::IsNullOrWhiteSpace($entered)) {
    Write-Host "回车自动递增为: $nextName" -ForegroundColor DarkGray
    $entered = Read-Host "请输入新版本号(留空则用 $nextName)"
}

$newName = $nextName
if (-not [string]::IsNullOrWhiteSpace($entered)) {
    $candidate = $entered.Trim()
    if ($candidate -notmatch '^\d+(\.\d+){0,3}$') {
        Write-Host "版本号格式不对, 应形如 1.0.2.22" -ForegroundColor Red
        exit 1
    }
    $parts = @($candidate.Split('.'))
    while ($parts.Count -lt 4) { $parts += '0' }
    $newName = ($parts[0..3] -join '.')
}

$newCode = $curCode + 1
$text = [regex]::Replace($text, 'versionCode\s*=\s*\d+', "versionCode = $newCode")
$text = [regex]::Replace($text, 'versionName\s*=\s*"[^"]+"', "versionName = `"$newName`"")
[System.IO.File]::WriteAllText($gradleFile, $text, $utf8NoBom)

Write-Host ""
Write-Host "版本号: $curName -> $newName, versionCode $curCode -> $newCode" -ForegroundColor Green
Write-Host "开始打包..." -ForegroundColor Cyan
& (Join-Path $here "build_apk.ps1")
if ($LASTEXITCODE -ne 0) {
    Write-Host "打包失败, 版本号已改为 $newName (versionCode $newCode)" -ForegroundColor Red
    exit $LASTEXITCODE
}

$apk = Get-ChildItem (Join-Path $here "dist") -Filter *.apk -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if ($apk) {
    Write-Host ""
    Write-Host "完成: $newName  $($apk.FullName)  $([math]::Round($apk.Length / 1MB, 1)) MB" -ForegroundColor Green
}
