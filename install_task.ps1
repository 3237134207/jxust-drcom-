# =============================================================================
#  江理红旗校区 Dr.COM 自动登录 —— 计划任务安装 / 查看 / 卸载
#
#  用法（普通 PowerShell 窗口即可）：
#     powershell -ExecutionPolicy Bypass -File .\install_task.ps1            # 安装（会弹一次 UAC）
#     powershell -ExecutionPolicy Bypass -File .\install_task.ps1 -Status    # 查看
#     powershell -ExecutionPolicy Bypass -File .\install_task.ps1 -Remove    # 卸载
#
#  说明：DrClient.exe 的清单是 requireAdministrator，只有以管理员权限运行的守护进程
#        才能结束/重启它、才能点掉客户端的「网络选择」弹窗。
#        因此注册的任务使用「最高权限」运行，安装时需要提权一次。
#
#  全过程会写日志：logs\install_task.log（提权后的窗口一闪而过也能查原因）
# =============================================================================
param(
    [switch]$Remove,
    [switch]$Status,
    [switch]$RunNow,
    [switch]$NoElevate
)

$ErrorActionPreference = 'Stop'
$TaskName = 'JXUST-DrCom-AutoLogin'
$Root     = Split-Path -Parent $MyInvocation.MyCommand.Path
$Script   = Join-Path $Root 'drcom.py'
$LogFile  = Join-Path $Root 'logs\install_task.log'

function Write-Log($m) {
    try {
        $dir = Split-Path -Parent $LogFile
        if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
        Add-Content -Path $LogFile -Value ("[{0}] {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $m) -Encoding utf8
    } catch { }
}
function Write-Step($m) { Write-Host "  $m" -ForegroundColor Cyan; Write-Log "STEP  $m" }
function Write-Ok($m)   { Write-Host "  OK  $m" -ForegroundColor Green; Write-Log "OK    $m" }
function Write-Warn2($m){ Write-Host "  !!  $m" -ForegroundColor Yellow; Write-Log "WARN  $m" }

trap {
    Write-Log ("ERROR " + $_.Exception.Message)
    Write-Host ("  XX  " + $_.Exception.Message) -ForegroundColor Red
    break
}

function Test-Admin {
    ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-PythonExe {
    $all = @(Get-Command pythonw.exe -All -ErrorAction SilentlyContinue) +
           @(Get-Command python.exe  -All -ErrorAction SilentlyContinue)
    # 优先真实安装路径，排除 WindowsApps 的商店别名（计划任务里跑不稳）
    $preferred = @($all | Where-Object { $_.Source -and $_.Source -notmatch '\\WindowsApps\\' })
    $pick = if ($preferred.Count -gt 0) { $preferred[0] } else { $all[0] }
    if (-not $pick) { throw "找不到 pythonw.exe / python.exe（请确认已安装 Python 并加入 PATH）" }
    return [string]$pick.Source
}

if (-not (Test-Path $Script)) { throw "找不到主程序：$Script" }
Write-Log ("=== 启动 install_task.ps1  参数: Remove=$Remove Status=$Status RunNow=$RunNow NoElevate=$NoElevate  Admin=" + (Test-Admin))

# ---------------------------------------------------------------- 查看状态
if ($Status) {
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not $task) {
        Write-Warn2 "计划任务 $TaskName 尚未安装"
        exit 1
    }
    $task | Select-Object TaskName, State | Format-List
    Get-ScheduledTaskInfo -TaskName $TaskName |
        Select-Object LastRunTime, LastTaskResult, NextRunTime, NumberOfMissedRuns | Format-List
    $lock = Join-Path $Root '.watch.lock'
    if (Test-Path $lock) {
        $pidText = (Get-Content $lock -Raw).Trim()
        $alive = Get-Process -Id $pidText -ErrorAction SilentlyContinue
        Write-Host "守护进程: PID $pidText  $(if ($alive) { '运行中' } else { '已退出（锁文件残留）' })"
    } else {
        Write-Host "守护进程: 未运行"
    }
    exit 0
}

# ---------------------------------------------------------------- 卸载
if ($Remove) {
    if (-not (Test-Admin) -and -not $NoElevate) {
        Write-Step "卸载需要管理员权限，正在提权……（UAC 选「是」）"
        Start-Process powershell -Verb RunAs -Wait -ArgumentList @(
            '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"", '-Remove'
        )
        exit
    }
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($task) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Ok "已删除计划任务 $TaskName"
    } else {
        Write-Warn2 "计划任务 $TaskName 本来就没有"
    }
    $lock = Join-Path $Root '.watch.lock'
    if (Test-Path $lock) {
        $pidText = (Get-Content $lock -Raw).Trim()
        if (Get-Process -Id $pidText -ErrorAction SilentlyContinue) {
            Stop-Process -Id $pidText -Force -ErrorAction SilentlyContinue
            Write-Ok "已停止守护进程 PID $pidText"
        }
        Remove-Item $lock -Force -ErrorAction SilentlyContinue
    }
    exit 0
}

# ---------------------------------------------------------------- 安装（需要提权）
if (-not (Test-Admin)) {
    if ($NoElevate) {
        Write-Warn2 "未提权：任务将以普通权限运行，只能做网页认证，无法重启客户端、也点不动弹窗"
    } else {
        Write-Step "安装需要管理员权限（一次 UAC），正在提权……"
        $fwd = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"")
        if ($RunNow) { $fwd += '-RunNow' }
        try {
            Start-Process powershell -Verb RunAs -Wait -ArgumentList $fwd
            Write-Step "提权进程已结束，请用 -Status 查看结果（详细过程见 logs\install_task.log）"
        } catch {
            Write-Warn2 "提权被取消：$($_.Exception.Message)"
            Write-Warn2 "可以改用：powershell -ExecutionPolicy Bypass -File .\install_task.ps1 -NoElevate"
            exit 1
        }
        exit
    }
}

$py     = Get-PythonExe
$level  = if (Test-Admin) { 'Highest' } else { 'Limited' }

Write-Step "Python  : $py"
Write-Step "主程序  : $Script"
Write-Step "运行权限: $level"

$cfgPath = Join-Path $Root 'config.json'
if (-not (Test-Path $cfgPath)) {
    Write-Warn2 "config.json 不存在，请先运行一次 python drcom.py status 生成并填写账号"
}

$exePath = Join-Path $Root 'JXUST-DrCom.exe'
if (Test-Path $exePath) {
    # 首选 exe（自带设置界面）；没有 exe 才回退到 pythonw + drcom.py
    $action = New-ScheduledTaskAction -Execute $exePath -Argument "watch" -WorkingDirectory $Root
} else {
    $action = New-ScheduledTaskAction `
        -Execute $py `
        -Argument "`"$Script`" watch" `
        -WorkingDirectory $Root
}

$tLogon = New-ScheduledTaskTrigger -AtLogOn
# 每 15 分钟补一次：守护进程万一挂了能重拉；脚本内有单实例锁，不会重复跑
try {
    $tLogon.Repetition = (New-ScheduledTaskTrigger -Once -At (Get-Date).Date `
        -RepetitionInterval (New-TimeSpan -Minutes 15) `
        -RepetitionDuration (New-TimeSpan -Days 3650)).Repetition
} catch {
    Write-Warn2 "重复触发设置失败（不影响开机自启）: $($_.Exception.Message)"
}

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)

$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" `
    -LogonType Interactive -RunLevel $level

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $tLogon `
    -Settings $settings -Principal $principal -Force `
    -Description "江西理工大学红旗校区 Dr.COM 有线校园网自动登录 / 断线重连" | Out-Null

Write-Ok "已注册计划任务：$TaskName（登录 Windows 时自动启动，后台无窗口）"

if ($RunNow) {
    Start-ScheduledTask -TaskName $TaskName
    Write-Ok "已立即启动一次"
}

Write-Host ""
Write-Host "  常用操作：" -ForegroundColor Gray
Write-Host "    查看状态 : powershell -ExecutionPolicy Bypass -File .\install_task.ps1 -Status" -ForegroundColor Gray
Write-Host "    卸载     : powershell -ExecutionPolicy Bypass -File .\install_task.ps1 -Remove" -ForegroundColor Gray
Write-Host "    看日志   : Get-Content .\logs\auto_login_$(Get-Date -Format yyyyMMdd).log -Wait" -ForegroundColor Gray