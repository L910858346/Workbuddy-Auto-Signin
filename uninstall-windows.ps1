# uninstall-windows.ps1 — WorkBuddy 开机自启领取 · 卸载（Windows）
#
# 安装只做一件事：写一个「启动」文件夹快捷方式。卸载就把它删掉。
#
# 只动这一样：不删脚本文件、不动登录态、不写注册表、不改环境变量，也不删日志。
# 日志位置会在结尾打印，要删自己删。
#
# 用法：在本目录下，用 PowerShell 运行
#     powershell -ExecutionPolicy Bypass -File .\uninstall-windows.ps1

$ErrorActionPreference = "Stop"

$ShortcutName = "WorkBuddy 自动签到.lnk"

Write-Host ""
Write-Host "WorkBuddy 开机自启领取 · 卸载" -ForegroundColor Cyan
Write-Host ("-" * 46) -ForegroundColor DarkGray

$failed = @()

# --- 1. 启动文件夹快捷方式 ---
Write-Host ("  {0,-30}" -f "启动文件夹快捷方式") -NoNewline
$startup = [Environment]::GetFolderPath("Startup")
$linkPath = Join-Path $startup $ShortcutName
if (-not (Test-Path -LiteralPath $linkPath)) {
    Write-Host " 未安装，跳过" -ForegroundColor DarkGray
} else {
    try {
        Remove-Item -LiteralPath $linkPath -Force -ErrorAction Stop
    } catch {
        Write-Host " 删除失败" -ForegroundColor Red
        Write-Host ("      {0}" -f $_.Exception.Message) -ForegroundColor Red
        Write-Host ('      可手动删除：Remove-Item -LiteralPath "{0}" -Force' -f $linkPath) -ForegroundColor Yellow
        $failed += "shortcut"
    }
    if (Test-Path -LiteralPath $linkPath) {
        Write-Host " 命令返回成功但文件仍在" -ForegroundColor Red
        $failed += "shortcut"
    } else {
        Write-Host " 已删除" -ForegroundColor Green
    }
}

Write-Host ""
Write-Host "[日志]" -ForegroundColor Cyan
$thisDir = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }
$logPath = Join-Path $thisDir "signin.log"
if (Test-Path -LiteralPath $logPath) {
    Write-Host "  保留 $logPath" -ForegroundColor DarkGray
    Write-Host ('  （如需一并删除：Remove-Item -LiteralPath "{0}" -Force）' -f $logPath) -ForegroundColor DarkGray
} else {
    Write-Host "  （还没有日志文件）" -ForegroundColor DarkGray
}

Write-Host ""
if ($failed.Count -gt 0) {
    Write-Host ("未完成：{0}。" -f ($failed -join "、")) -ForegroundColor Red
    Write-Host "若提示拒绝访问（0x80070005），请用安装时的同一 Windows 账号以管理员身份重跑。" -ForegroundColor Yellow
    exit 1
}

Write-Host "完成：开机自启已移除。" -ForegroundColor Green
Write-Host ""
Write-Host "以后想恢复：powershell -ExecutionPolicy Bypass -File .\install-windows.ps1" -ForegroundColor DarkGray
Write-Host ""
