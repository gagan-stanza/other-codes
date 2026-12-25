$ErrorActionPreference = "Stop"

$ScriptDirectory = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonExe = Join-Path $env:LOCALAPPDATA "Microsoft\WindowsApps\python.exe"
$ScriptPath = Join-Path $ScriptDirectory "SCC_RealTime_JOB.py"
$LogFile = Join-Path $ScriptDirectory "daily_sync_local.log"

if (-not (Test-Path -LiteralPath $PythonExe)) {
    throw "Python executable not found: $PythonExe"
}

if (-not (Test-Path -LiteralPath $ScriptPath)) {
    throw "Script not found: $ScriptPath"
}

Set-Location -LiteralPath $ScriptDirectory
Add-Content -LiteralPath $LogFile -Value ("[{0}] Starting SCC_RealTime_JOB.py" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"))

& $PythonExe $ScriptPath 2>&1 | Tee-Object -FilePath $LogFile -Append
$ExitCode = $LASTEXITCODE

if ($ExitCode -ne 0) {
    Add-Content -LiteralPath $LogFile -Value ("[{0}] ERROR: SCC_RealTime_JOB.py exited with code {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $ExitCode)
    exit $ExitCode
}

Add-Content -LiteralPath $LogFile -Value ("[{0}] SCC_RealTime_JOB.py completed successfully" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"))
