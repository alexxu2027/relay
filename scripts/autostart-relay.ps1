# Keeps Relay running on this PC: starts it when you sign in to Windows and again if it stops.
#
#   .\scripts\autostart-relay.ps1            # set it up and start Relay now
#   .\scripts\autostart-relay.ps1 -Restart   # after changing the code
#   .\scripts\autostart-relay.ps1 -Stop      # stop Relay until the next sign-in, and close the public address
#   .\scripts\autostart-relay.ps1 -Remove    # stop it and don't start it again
#
# A scheduled task for the current user, without administrator rights. It runs only while you're
# signed in (a locked screen is fine; sleep or signing out is not). Log: var\logs\relay.log.

param([switch]$Restart, [switch]$Stop, [switch]$Remove)

$ErrorActionPreference = 'Stop'
$name = 'Relay'
$repo = Split-Path -Parent $PSScriptRoot
$runner = Join-Path $PSScriptRoot 'keep-relay-running.ps1'
$ts = 'C:\Program Files\Tailscale\tailscale.exe'

function Stop-Relay {
    if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) { Stop-ScheduledTask -TaskName $name }
    # Stopping the task can leave its programs behind. Only touch ones started from this folder:
    # first the keeper and the start script, so nothing starts the app again, then the app.
    $all = Get-CimInstance Win32_Process
    $mine = @($all | Where-Object { $_.Name -in 'powershell.exe', 'cmd.exe' -and $_.ProcessId -ne $PID -and
        "$($_.CommandLine)" -match [regex]::Escape($PSScriptRoot) + '\\(keep-relay-running|start-relay)\.ps1' -and "$($_.CommandLine)" -notmatch '-Local' })
    $mine | Sort-Object { $_.CommandLine -notmatch 'keep-relay-running' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    foreach ($c in @(Get-NetTCPConnection -State Listen -LocalPort 8000 -ErrorAction SilentlyContinue)) {
        $p = $all | Where-Object ProcessId -eq $c.OwningProcess
        if ("$($p.CommandLine)" -match [regex]::Escape($repo)) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
        else { Write-Warning "Port 8000 is used by another program ($($p.Name)); left alone." }
    }
    # Otherwise the public address would keep pointing at port 8000, whatever runs there next.
    if (Test-Path $ts) { $ErrorActionPreference = 'Continue'; & $ts funnel --https=443 off 2>$null | Out-Null }
}

if ($Stop -or $Remove) {
    Stop-Relay
    if ($Remove) { Unregister-ScheduledTask -TaskName $name -Confirm:$false; Write-Host "Removed. Relay won't start by itself any more." }
    else { Write-Host 'Relay is stopped until you next sign in to Windows, or run this script again.' }
    return
}

if (-not $Restart) {
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$runner`"" -WorkingDirectory $repo
    # No time limit (the default stops a task after 3 days), and never two at once.
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName $name -Action $action -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $me) -Settings $settings -Description 'Runs Relay while you are signed in.' -Force | Out-Null
}
Stop-Relay
for ($i = 0; $i -lt 20 -and (Get-NetTCPConnection -State Listen -LocalPort 8000 -ErrorAction SilentlyContinue); $i++) { Start-Sleep -Milliseconds 500 }
Start-ScheduledTask -TaskName $name
for ($i = 0; $i -lt 60; $i++) {
    try { if ((Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 'http://127.0.0.1:8000/ready').StatusCode -eq 200) { Write-Host 'Relay is running, and starts by itself when you sign in.'; return } } catch {}
    Start-Sleep -Seconds 1
}
throw "Relay didn't come up within a minute. Look at $repo\var\logs\relay.log"
