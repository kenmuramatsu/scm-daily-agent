param([Parameter(Mandatory=$true)][string]$Company, [ValidateSet("silver","sealed","inbox")][string]$Mode="silver", [string]$Python="python")
$ErrorActionPreference="Stop"
$env:PYTHONUTF8="1"
& $Python (Join-Path $PSScriptRoot "daily_job.py") --company $Company --mode $Mode
exit $LASTEXITCODE
