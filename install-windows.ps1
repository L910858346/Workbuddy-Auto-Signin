# install-windows.ps1 — WorkBuddy 开机自启领取（Windows）
#
# 协议：MIT
#
# 本脚本只做一件事：把 boot_claim.py 放进当前用户的「启动」文件夹，开机登录时运行一次。
# 不注册任何计划任务：启动文件夹本身只在登录时拉起一次，不会重复触发。
#
# 用法：在本目录下，用 PowerShell 运行
#     powershell -ExecutionPolicy Bypass -File .\install-windows.ps1

$ErrorActionPreference = "Stop"

# ====== 一般不用改；自动探测失败时手动填这两个 ======
$ManualPythonw = ""   # 例如 C:\Python313\pythonw.exe
$ManualBoot    = ""   # 例如 C:\Users\You\Desktop\checkin\boot_claim.py
# ====================================================

$ShortcutName = "WorkBuddy 自动签到.lnk"

# 真实的 pythonw.exe 才算数：Windows 应用商店的「应用执行别名」在
# %LOCALAPPDATA%\Microsoft\WindowsApps\pythonw.exe 放的是 0 字节占位文件，
# 双击只会弹出商店页面，不能用来跑脚本。
function Test-RealPythonw([string]$path) {
    if (-not $path) { return $false }
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { return $false }
    try { return ((Get-Item -LiteralPath $path -Force).Length -gt 0) } catch { return $false }
}

function Find-Pythonw {
    $c = (Get-Command pythonw -ErrorAction SilentlyContinue).Source
    if (Test-RealPythonw $c) { return $c }

    $py = (Get-Command python -ErrorAction SilentlyContinue).Source
    if ($py) {
        $c = Join-Path (Split-Path $py) "pythonw.exe"
        if (Test-RealPythonw $c) { return $c }
    }

    foreach ($pat in @(
        "C:\Python3*\pythonw.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python3*\pythonw.exe",
        "C:\Program Files\Python3*\pythonw.exe"
    )) {
        $hit = Get-ChildItem $pat -ErrorAction SilentlyContinue |
               Sort-Object FullName -Descending | Select-Object -First 1
        if ($hit -and (Test-RealPythonw $hit.FullName)) { return $hit.FullName }
    }

    $launcher = Join-Path $env:SystemRoot "py.exe"
    if (Test-Path -LiteralPath $launcher) {
        try {
            $exe = (& $launcher -3 -c "import sys;print(sys.executable)" 2>$null | Select-Object -Last 1)
            if ($exe) {
                $c = Join-Path (Split-Path $exe.Trim()) "pythonw.exe"
                if (Test-RealPythonw $c) { return $c }
            }
        } catch { }
    }
    return $null
}

Write-Host ""
Write-Host "WorkBuddy 开机自启领取 · 安装" -ForegroundColor Cyan
Write-Host ("-" * 52) -ForegroundColor DarkGray

# --- 1. 定位 pythonw.exe ---
Write-Host "[1/3] 定位 pythonw.exe ..." -NoNewline
$pythonw = $ManualPythonw
if (-not (Test-RealPythonw $pythonw)) { $pythonw = Find-Pythonw }
if (-not (Test-RealPythonw $pythonw)) {
    Write-Host " 失败" -ForegroundColor Red
    Write-Host "没找到可用的 pythonw.exe。请先安装 Python 3（安装时勾选 Add to PATH），或把脚本顶部的 `$ManualPythonw 填成完整路径。" -ForegroundColor Yellow
    exit 1
}
Write-Host " $pythonw" -ForegroundColor Green

# --- 2. 定位 boot_claim.py ---
Write-Host "[2/3] 定位 boot_claim.py ..." -NoNewline
$boot = $ManualBoot
if (-not $boot -or -not (Test-Path -LiteralPath $boot)) {
    if ($PSScriptRoot) { $boot = Join-Path $PSScriptRoot "boot_claim.py" }
}
if (-not $boot -or -not (Test-Path -LiteralPath $boot)) { $boot = Join-Path (Get-Location) "boot_claim.py" }
if (-not $boot -or -not (Test-Path -LiteralPath $boot)) {
    Write-Host " 失败" -ForegroundColor Red
    Write-Host "没找到 boot_claim.py。请把本脚本和 boot_claim.py 放在同一目录后重跑。" -ForegroundColor Yellow
    exit 1
}
$boot = (Resolve-Path -LiteralPath $boot).Path
$bootDir = Split-Path -Parent $boot
Write-Host " $boot" -ForegroundColor Green

# --- 3. 写入「启动」文件夹快捷方式 ---
Write-Host "[3/3] 注册开机自启 ..." -NoNewline
$startup = [Environment]::GetFolderPath("Startup")
if (-not $startup -or -not (Test-Path -LiteralPath $startup)) {
    Write-Host " 失败" -ForegroundColor Red
    Write-Host "找不到当前用户的「启动」文件夹。" -ForegroundColor Yellow
    exit 1
}
$linkPath = Join-Path $startup $ShortcutName
try {
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($linkPath)
    $shortcut.TargetPath = $pythonw
    $shortcut.Arguments = ('"{0}"' -f $boot)
    $shortcut.WorkingDirectory = $bootDir
    $shortcut.WindowStyle = 7                      # 最小化：本来就没有窗口，双保险
    $shortcut.Description = "WorkBuddy 开机一次性领取签到（国内版 / 国际版当前登录账号各领一次后自动退出）"
    $shortcut.Save()
} catch {
    Write-Host " 失败" -ForegroundColor Red
    Write-Host ("创建快捷方式失败：{0}" -f $_.Exception.Message) -ForegroundColor Red
    exit 1
}
if (-not (Test-Path -LiteralPath $linkPath)) {
    Write-Host " 失败" -ForegroundColor Red
    Write-Host "快捷方式没有落盘。" -ForegroundColor Yellow
    exit 1
}
Write-Host " 已写入启动文件夹" -ForegroundColor Green

Write-Host ""
Write-Host "完成。开机登录后会运行一次，跑完自行退出：" -ForegroundColor Green
Write-Host ("  快捷方式  {0}" -f $linkPath) -ForegroundColor DarkGray
Write-Host ("  目标      {0} `"{1}`"" -f $pythonw, $boot) -ForegroundColor DarkGray
Write-Host ""
Write-Host "本脚本不做的事：" -ForegroundColor Cyan
Write-Host "  注册计划任务 / 定时签到 —— 只写一个开机启动项" -ForegroundColor DarkGray
Write-Host "  成长中心 / 定时领取 —— 只在开机时为国内版 / 国际版当前登录的账号各领一次" -ForegroundColor DarkGray
Write-Host ""
Write-Host "日志：$bootDir\signin.log" -ForegroundColor Cyan
Write-Host "手动跑一次验证：" -ForegroundColor DarkGray
Write-Host ("  python `"{0}`"" -f $boot) -ForegroundColor DarkGray
Write-Host ""
Write-Host "卸载：" -ForegroundColor DarkGray
Write-Host '  powershell -ExecutionPolicy Bypass -File .\uninstall-windows.ps1' -ForegroundColor DarkGray
Write-Host ""
