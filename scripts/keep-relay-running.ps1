# Runs start-relay.ps1 and starts it again whenever it stops. Used by the "Relay" scheduled task
# (scripts\autostart-relay.ps1); there is no window, so output goes to var\logs\relay.log.
#
# Waits longer after each quick failure (10 seconds up to 5 minutes), because just after sign-in
# the database or Tailscale may not be ready yet.

$repo = Split-Path -Parent $PSScriptRoot
$logs = Join-Path $repo 'var\logs'
New-Item -ItemType Directory -Force $logs | Out-Null
$log = Join-Path $logs 'relay.log'
$start = Join-Path $PSScriptRoot 'start-relay.ps1'
$wait = 10

while ($true) {
    if ((Test-Path $log) -and (Get-Item $log).Length -gt 5MB) { Move-Item -Force $log "$log.old" }
    $began = Get-Date
    # cmd does the redirecting: Windows PowerShell would wrap every log line in an error record.
    cmd /c "echo --- starting %date% %time% >> `"$log`" & powershell -NoProfile -ExecutionPolicy Bypass -File `"$start`" >> `"$log`" 2>&1"
    if (((Get-Date) - $began).TotalMinutes -ge 5) { $wait = 10 }
    cmd /c "echo --- stopped %date% %time%, trying again in $wait seconds >> `"$log`""
    Start-Sleep -Seconds $wait
    $wait = [math]::Min($wait * 2, 300)
}
