# Create (or replace) the "LIST_ID_A Delinquent Dialer Auto" Task Scheduler job (name kept; since 11/19/2026 it sends the 0 Pay list, PrivateCompany7 LIST_ID_B):
#   Mon-Sat 8:35 AM local (CT on this PC), hidden, DISABLED.
# Does not enable it. Does not start it. Does not touch any other task.
# Never names a variable PID (PowerShell reserved).
$ErrorActionPreference = 'Stop'
$taskName = 'LIST_ID_A Delinquent Dialer Auto'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$vbs = Join-Path $root 'run_auto_LIST_ID_A_hidden.vbs'
if (-not (Test-Path -LiteralPath $vbs)) { throw "Missing $vbs" }
$python = 'C:\Users\<user>\AppData\Local\Programs\Python\Python314\pythonw.exe'
$script = Join-Path $root 'auto_LIST_ID_A.py'
if (-not (Test-Path -LiteralPath $python)) { throw "Missing $python" }
if (-not (Test-Path -LiteralPath $script)) { throw "Missing $script" }

$action = New-ScheduledTaskAction -Execute 'C:\WINDOWS\System32\wscript.exe' `
    -Argument "//B `"$vbs`"" `
    -WorkingDirectory $root

# 8:35 AM local, Monday-Saturday. StartBoundary uses this PC's local zone (CT).
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday,Saturday -At 8:35AM

$settings = New-ScheduledTaskSettingsSet `
    -Hidden `
    -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2)
$settings.StartWhenAvailable = $false
$settings.DisallowStartIfOnBatteries = $false

$principal = New-ScheduledTaskPrincipal -UserId '<user>' -LogonType Interactive -RunLevel Limited

$desc = 'Monday-Saturday 8:35 AM CT: fresh Test PC2 refresh, then email the 0 Pay Dialer list - PrivateCompany7 list LIST_ID_B - (same Bot_Report route as the PC2 Cron Chain panel button; auto_LIST_ID_A.py --dialer-id zero_pay is the default; LIST_ID_A is button-only since 11/19/2026). Grok 2026-11-14, switched to 0 Pay 2026-11-19.'

$existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($existing) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
}

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal -Description $desc | Out-Null

Disable-ScheduledTask -TaskName $taskName | Out-Null

$t = Get-ScheduledTask -TaskName $taskName
$info = $t | Get-ScheduledTaskInfo
Write-Output "TASK=$($t.TaskName)"
Write-Output "STATE=$($t.State)"
Write-Output "ENABLED=$($t.Settings.Enabled)"
Write-Output "HIDDEN=$($t.Settings.Hidden)"
Write-Output "MULTIPLE=$($t.Settings.MultipleInstances)"
Write-Output "START_WHEN_AVAILABLE=$($t.Settings.StartWhenAvailable)"
Write-Output "ACTION=$($t.Actions.Execute) $($t.Actions.Arguments)"
Write-Output "WORK_DIR=$($t.Actions.WorkingDirectory)"
Write-Output "USER=$($t.Principal.UserId) LOGON=$($t.Principal.LogonType)"
foreach ($tg in @($t.Triggers)) {
    Write-Output "TRIGGER_START=$($tg.StartBoundary) DAYS=$($tg.DaysOfWeek) ENABLED=$($tg.Enabled)"
}
Write-Output "NEXT_RUN=$($info.NextRunTime)"
Write-Output "LAST_RUN=$($info.LastRunTime)"
Write-Output "LAST_RESULT=$($info.LastTaskResult)"
