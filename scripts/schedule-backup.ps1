# Schedules a daily Relay backup on this PC, for the current user (no admin rights needed).
#
#   .\scripts\schedule-backup.ps1            # every day at 13:00, newest 14 kept, in %USERPROFILE%\Relay backups
#   .\scripts\schedule-backup.ps1 -Remove
#
# It runs while you're signed in; a missed run happens as soon as it can. Results go to
# backup.log in the backup folder. The backups are on the same disk as Relay, so they help with
# mistakes and damaged data, not with a dead disk. They contain project files and password
# hashes: keep them private.

param([string]$Folder = (Join-Path $env:USERPROFILE 'Relay backups'), [string]$At = '13:00', [int]$Keep = 14, [switch]$Remove)

$ErrorActionPreference = 'Stop'
$name = 'Relay daily backup'
if ($Remove) { Unregister-ScheduledTask -TaskName $name -Confirm:$false; Write-Host "Removed '$name'. Existing backups were kept."; return }
$repo = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repo '.venv\Scripts\pythonw.exe'  # no console window
if (-not (Test-Path $python)) { throw 'Run uv sync --all-packages first.' }
$action = New-ScheduledTaskAction -Execute $python -Argument "-m relay_api.admin backup-daily --dir `"$Folder`" --keep $Keep" -WorkingDirectory $repo
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName $name -Action $action -Trigger (New-ScheduledTaskTrigger -Daily -At $At) -Settings $settings -Description 'Backs up the Relay database and files.' -Force | Out-Null
Write-Host "Scheduled '$name' every day at $At, into $Folder"
