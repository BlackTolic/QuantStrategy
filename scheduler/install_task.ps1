<#
.SYNOPSIS
    把 scheduler.daily_job 注册为 Windows 计划任务(每天 16:30 跑一次)。

.DESCRIPTION
    - 任务名: QuantStrategy-DailySync
    - 触发: 每天 DAILY_SYNC_CRON_HOUR:DAILY_SYNC_CRON_MINUTE(默认 16:30)
    - 行为: 跑 python -m scheduler.daily_job run-now
    - 已存在同名任务时,先 Unregister 再 Register(幂等)
    - 打印 Get-ScheduledTask 输出做最后确认

.NOTES
    必须用当前用户身份执行(避免在 SYSTEM 上下文下没有 .venv 访问权限)。
    若 .venv 不在 <PROJECT_ROOT>\.venv,请修改 $venvPython 变量。
#>

$ErrorActionPreference = 'Stop'

# --- 1. 解析项目根和虚拟环境 -----------------------------------------
$scriptRoot  = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = (Resolve-Path (Join-Path $scriptRoot '..')).Path
$venvPython  = Join-Path $projectRoot '.venv\Scripts\python.exe'

if (-not (Test-Path -Path $venvPython -PathType Leaf)) {
    Write-Host "[ERR] 找不到 Python 解释器: $venvPython" -ForegroundColor Red
    Write-Host "      请先创建虚拟环境: python -m venv .venv"
    exit 1
}

# --- 2. 解析 cron 时间(允许环境变量覆盖) ----------------------------
$hour   = if ($env:DAILY_SYNC_CRON_HOUR)   { $env:DAILY_SYNC_CRON_HOUR }   else { '16' }
$minute = if ($env:DAILY_SYNC_CRON_MINUTE) { $env:DAILY_SYNC_CRON_MINUTE } else { '30' }
$atTime = ('{0:D2}:{1:D2}' -f [int]$hour, [int]$minute)

# --- 3. 组装 Action / Trigger ----------------------------------------
$action = New-ScheduledTaskAction `
    -Execute $venvPython `
    -Argument '-m scheduler.daily_job run-now' `
    -WorkingDirectory $projectRoot

$trigger = New-ScheduledTaskTrigger -Daily -At $atTime

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 60)

# --- 4. 注册(已存在则先 Unregister) --------------------------------
$taskName = 'QuantStrategy-DailySync'
$existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "[INFO] 任务已存在,先注销旧任务: $taskName"
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
}

Register-ScheduledTask `
    -TaskName $taskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description 'QuantStrategy: 每个交易日收盘后自动同步 A 股数据到本地 SQLite' `
    | Out-Null

# --- 5. 验证 --------------------------------------------------------
Write-Host ''
Write-Host '[OK] 计划任务已注册:' -ForegroundColor Green
Get-ScheduledTask -TaskName $taskName | Format-List TaskName, State, @{Name='NextRun';Expression={(([xml](Get-ScheduledTask -TaskName $taskName).XML).Task.Triggers.CalendarTrigger.NextStart).ToLocalTime().ToString('yyyy-MM-dd HH:mm:ss')}}
Write-Host ''
Write-Host '  命令:    ' $venvPython '-m scheduler.daily_job run-now'
Write-Host '  工作目录: ' $projectRoot
Write-Host '  触发时间: 每天 '$atTime
Write-Host ''
Write-Host '想立即跑一次:' $venvPython '-m scheduler.daily_job run-now'
Write-Host '想卸载任务:  Unregister-ScheduledTask -TaskName '"'$taskName'"' -Confirm:$false'
