$ErrorActionPreference = "Stop"

$TaskName = "DailySyncLocal"
$RunnerPath = Join-Path $PSScriptRoot "run_daily_sync_local.ps1"
$PowerShellExe = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"

if (-not (Test-Path -LiteralPath $RunnerPath)) {
    throw "Local runner not found: $RunnerPath"
}

$Action = New-ScheduledTaskAction `
    -Execute $PowerShellExe `
    -Argument ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}"' -f $RunnerPath)

$Trigger = New-ScheduledTaskTrigger -Daily -At "6:00AM"
$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 3)

$Principal = New-ScheduledTaskPrincipal `
    -UserId ("{0}\{1}" -f $env:USERDOMAIN, $env:USERNAME) `
    -LogonType S4U

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Principal $Principal `
    -Description "Runs SCC_RealTime_JOB.py locally every day at 6am." `
    -Force `
    -ErrorAction Stop | Out-Null

Write-Host "Scheduled task '$TaskName' created successfully."
