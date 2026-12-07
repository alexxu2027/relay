# Runs the real Relay app on this PC behind a temporary public Cloudflare tunnel.
#
#   .\scripts\start-app-tunnel.ps1                    # uses the database in .env (RELAY_DATABASE_URL)
#   .\scripts\start-app-tunnel.ps1 -Database relay_dryrun -Fresh
#
# -Database  use another database on the same local server (same login as .env).
# -Fresh     drop and recreate that database and its storage folder first. Refuses for "relay".
#
# The tunnel address (https://<random>.trycloudflare.com) changes every run, so a connector
# added in Claude has to be re-added each time (ISSUES L1). Close the window or press Ctrl+C to stop
# both the app and the tunnel. Needs uv (or `python -m uv`) and cloudflared on PATH.

param(
    [string]$Database = '',
    [switch]$Fresh,
    [int]$Port = 8000
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$envFile = Join-Path $repo '.env'
if (-not (Test-Path $envFile)) { throw '.env missing. Run scripts\dev-db-setup.ps1 first.' }
$lines = Get-Content $envFile
function Get-EnvValue($name) { ($lines | Where-Object { $_ -like "$name=*" } | Select-Object -First 1) -replace "^$name=", '' }

$dbUrl = Get-EnvValue 'RELAY_DATABASE_URL'
if (-not $dbUrl) { throw 'RELAY_DATABASE_URL missing from .env' }
$storage = Join-Path $repo 'var\storage'
if ($Database) {
    if ($Database -notmatch '^[a-z_][a-z0-9_]*$') { throw "Bad database name: $Database" }
    $dbUrl = $dbUrl -replace '/[^/]+$', "/$Database"
    $storage = Join-Path $repo "var\$Database-storage"
}

if ($Fresh) {
    if (-not $Database -or $Database -in @('relay', 'relay_test')) { throw '-Fresh needs -Database with a throwaway name (not relay or relay_test).' }
    $psql = 'C:\Program Files\PostgreSQL\17\bin\psql.exe'
    $env:PGPASSWORD = Get-EnvValue 'POSTGRES_SUPERUSER_PASSWORD'
    $env:PGOPTIONS = '-c client_min_messages=warning'  # PowerShell 5.1 treats psql notices on stderr as errors
    foreach ($sql in "drop database if exists $Database with (force)", "create database $Database owner relay") {
        & $psql -U postgres -h 127.0.0.1 -d postgres -v ON_ERROR_STOP=1 -qc $sql
        if ($LASTEXITCODE) { throw "psql failed: $sql" }
    }
    Remove-Item Env:PGPASSWORD, Env:PGOPTIONS
    if (Test-Path $storage) { Remove-Item -Recurse -Force $storage }
    Write-Host "Fresh database $Database and storage folder."
}

$logDir = Join-Path $repo 'var'
New-Item -ItemType Directory -Force $logDir | Out-Null
$tunnelLog = Join-Path $logDir 'app-tunnel.log'
if (Test-Path $tunnelLog) { Remove-Item $tunnelLog }

Write-Host 'Starting tunnel...'
$tunnel = Start-Process cloudflared -ArgumentList @('tunnel', '--no-autoupdate', '--url', "http://127.0.0.1:$Port") `
    -RedirectStandardError $tunnelLog -PassThru -WindowStyle Hidden
$publicHost = $null
for ($i = 0; $i -lt 60 -and -not $publicHost; $i++) {
    Start-Sleep -Seconds 1
    $m = Select-String -Path $tunnelLog -Pattern 'https://([a-z0-9-]+\.trycloudflare\.com)' -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($m) { $publicHost = $m.Matches[0].Groups[1].Value }
}
if (-not $publicHost) {
    Stop-Process -Id $tunnel.Id -ErrorAction SilentlyContinue
    throw "Tunnel did not start. See $tunnelLog"
}

$env:RELAY_DATABASE_URL = $dbUrl
$env:RELAY_STORAGE_DIR = $storage
$env:RELAY_BASE_URL = "https://$publicHost"
$env:RELAY_COOKIE_SECURE = 'true'
$env:RELAY_TRUST_PROXY = 'true'
$env:RELAY_API_PORT = "$Port"
Set-Content (Join-Path $logDir 'app-tunnel.url') "https://$publicHost" -Encoding ascii

function Invoke-Uv { if (Get-Command uv -ErrorAction SilentlyContinue) { & uv @args } else { & python -m uv @args } }
try {
    $ErrorActionPreference = 'Continue'  # alembic and uvicorn log to stderr; rely on exit codes
    Push-Location (Join-Path $repo 'apps\api')
    Invoke-Uv run alembic upgrade head
    if ($LASTEXITCODE) { throw 'Database migration failed.' }
    Write-Host ''
    Write-Host 'Relay is public at:' -NoNewline; Write-Host " https://$publicHost" -ForegroundColor Green
    Write-Host 'Connector URL for Claude:' -NoNewline; Write-Host " https://$publicHost/mcp" -ForegroundColor Green
    Write-Host ''
    Invoke-Uv run relay-api
}
finally {
    Pop-Location
    Stop-Process -Id $tunnel.Id -ErrorAction SilentlyContinue
    Remove-Item (Join-Path $logDir 'app-tunnel.url') -ErrorAction SilentlyContinue
    Write-Host 'App and tunnel stopped.'
}
