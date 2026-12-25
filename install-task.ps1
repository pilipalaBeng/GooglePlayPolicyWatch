# 只为当前用户安装独立晨检任务，不申请提升权限、不覆盖别人的同名任务。
[CmdletBinding()]
param([switch]$UpdateCode)
$ErrorActionPreference = 'Stop'
$name = 'Survivor-GooglePlay-PolicyWatch'
$root = Join-Path $env:LOCALAPPDATA 'SurvivorPlayPolicyWatch'
$app = Join-Path $root 'app'
$python = Join-Path $root 'venv\Scripts\python.exe'
$pythonw = Join-Path $root 'venv\Scripts\pythonw.exe'
$entry = Join-Path $app 'watch.py'
$arguments = '-B -X utf8 "' + $entry + '" run --scheduled'
if (!(Test-Path -LiteralPath $python) -or !(Test-Path -LiteralPath $pythonw)) { throw 'Install the isolated Python environment first. See README.' }
& $python -B -c "from importlib.metadata import version; assert version('webchanges') == '3.40.1'"
if ($LASTEXITCODE -ne 0) { throw 'Unexpected or missing webchanges version.' }
# 重装时保留用户配置和已有数据库，仅在显式指定时更新已部署的工具代码。
$existing = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue
if ($existing -and ($existing.Actions.Count -ne 1 -or $existing.Actions[0].Execute -ne $pythonw -or $existing.Actions[0].Arguments -ne $arguments)) {
    throw 'A different task already uses this name. Nothing was replaced.'
}
if ($existing) {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $owner = $existing.Principal.UserId
    if ($owner -notlike 'S-1-*') { $owner = ([Security.Principal.NTAccount]$owner).Translate([Security.Principal.SecurityIdentifier]).Value }
    $triggers = @($existing.Triggers)
    $correctSchedule = $triggers.Count -eq 1 -and $triggers[0].CimClass.CimClassName -eq 'MSFT_TaskDailyTrigger' -and $triggers[0].DaysInterval -eq 1 -and ([datetime]$triggers[0].StartBoundary).ToString('HH:mm:ss') -eq '09:00:00'
    if ($owner -ne $identity.User.Value -or $existing.Principal.LogonType -ne 'Interactive' -or $existing.Principal.RunLevel -ne 'Limited' -or !$correctSchedule -or !$triggers[0].Enabled -or !$existing.Settings.Enabled -or !$existing.Settings.StartWhenAvailable) {
        throw 'Existing task is not the expected enabled daily 09:00 job for this user. Inspect it; no change applied.'
    }
}
New-Item -ItemType Directory -Path $app -Force | Out-Null
$files = @('watch.py','sources.py','channels.py','mail_worker.py')
foreach ($file in $files) {
    $src = Join-Path $PSScriptRoot $file
    $dst = Join-Path $app $file
    if (!(Test-Path -LiteralPath $src -PathType Leaf)) { throw "Missing source file: $file" }
    if ((Test-Path -LiteralPath $dst) -and (Get-FileHash -LiteralPath $dst).Hash -ne (Get-FileHash -LiteralPath $src).Hash -and !$UpdateCode) {
        throw "Deployed file differs: $file. Review the change before running with -UpdateCode."
    }
}
foreach ($file in $files) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination (Join-Path $app $file) -Force
}
$settings = Join-Path $root 'settings.json'
if (!(Test-Path -LiteralPath $settings)) { Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'settings.template.json') -Destination $settings }
# 低权限交互登录方式：可在锁屏时工作；关机/注销错过的触发由计划任务尽可能补跑。
if (!$existing) {
    $action = New-ScheduledTaskAction -Execute $pythonw -Argument $arguments -WorkingDirectory $app
    $trigger = New-ScheduledTaskTrigger -Daily -At '09:00'
    $principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
    $options = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 20) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Settings $options -Description 'Read public Google Play policy pages once daily; preserve English diffs for release administrators.' | Out-Null
}
Get-ScheduledTaskInfo -TaskName $name | Select-Object TaskName,NextRunTime,LastRunTime,LastTaskResult
