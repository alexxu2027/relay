# Runs Relay on this PC at its permanent address, through Tailscale Funnel.
#
#   .\scripts\start-relay.ps1 -Local    # only this PC can open it. Use this first, to create your account.
#   .\scripts\start-relay.ps1           # public at https://<device>.<tailnet>.ts.net
#
# New accounts need an invite link (RELAY_SIGNUP=invite). The first account doesn't, so the
# public mode refuses to start until one exists. Press Ctrl+C to stop; that also turns off the
# public address. -Database uses another local database (for tests), with its own file folder.
#
# Needs: scripts\dev-db-setup.ps1 done once, uv, and Tailscale signed in with Funnel allowed.

param(
    [switch]$Local,
    [string]$Database = '',
    [int]$Port = 8000
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$envFile = Join-Path $repo '.env'
if (-not (Test-Path $envFile)) { throw '.env missing. Run scripts\dev-db-setup.ps1 first.' }
function Get-EnvValue($name) { (Get-Content $envFile | Where-Object { $_ -like "$name=*" } | Select-Object -First 1) -replace "^$name=", '' }

if (Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue) { throw "Port $Port is already in use. Is Relay already running?" }

$dbUrl = Get-EnvValue 'RELAY_DATABASE_URL'
if (-not $dbUrl) { throw 'RELAY_DATABASE_URL missing from .env' }
$storage = Join-Path $repo 'var\storage'
if ($Database) {
    if ($Database -notmatch '^[a-z_][a-z0-9_]*$') { throw "Bad database name: $Database" }
    $dbUrl = $dbUrl -replace '/[^/]+$', "/$Database"
    $storage = Join-Path $repo "var\$Database-storage"
}

# A fixed secret, made once, so file links given to an AI survive a restart.
if (-not (Get-EnvValue 'RELAY_LINK_SECRET')) {
    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create(); $rng.GetBytes($bytes); $rng.Dispose()
    $text = [IO.File]::ReadAllText($envFile)
    $gap = if ($text -and -not $text.EndsWith("`n")) { "`r`n" } else { '' }
    [IO.File]::AppendAllText($envFile, $gap + 'RELAY_LINK_SECRET=' + (($bytes | ForEach-Object { $_.ToString('x2') }) -join '') + "`r`n")
}

$ts = 'C:\Program Files\Tailscale\tailscale.exe'
if ($Local) {
    $baseUrl = "http://127.0.0.1:$Port"
} else {
    if (-not (Test-Path $ts)) { throw 'Tailscale is not installed.' }
    $st = (& $ts status --json) -join "`n" | ConvertFrom-Json
    if ($st.BackendState -ne 'Running') { throw "Tailscale is not connected ($($st.BackendState)). Run: tailscale up --hostname=relay" }
    $baseUrl = 'https://' + $st.Self.DNSName.TrimEnd('.')
}

$env:RELAY_DATABASE_URL = $dbUrl
$env:RELAY_STORAGE_DIR = $storage
$env:RELAY_BASE_URL = $baseUrl
$env:RELAY_API_PORT = "$Port"
$env:RELAY_LINK_SECRET = Get-EnvValue 'RELAY_LINK_SECRET'
$env:RELAY_SIGNUP = 'invite'
$env:RELAY_RATE_LIMITS = 'true'
$env:RELAY_COOKIE_SECURE = if ($Local) { 'false' } else { 'true' }
$env:RELAY_TRUST_PROXY = if ($Local) { 'false' } else { 'true' }

function Invoke-Uv { if (Get-Command uv -ErrorAction SilentlyContinue) { & uv @args } else { & python -m uv @args } }
$funnel = $false
Push-Location (Join-Path $repo 'apps\api')
try {
    $ErrorActionPreference = 'Continue'  # these programs log to stderr; rely on exit codes
    Invoke-Uv run alembic upgrade head
    if ($LASTEXITCODE) { throw 'Database migration failed.' }
    if (-not $Local) {
        Invoke-Uv run relay-admin accounts
        if ($LASTEXITCODE) { throw 'Not going public: there is no account yet, and a stranger could create the first one. Run this script with -Local, sign up, then run it again.' }
        & $ts funnel --bg --https=443 "http://127.0.0.1:$Port"
        if ($LASTEXITCODE) { throw 'Tailscale Funnel did not start. If it printed a link above, open it to allow Funnel, then run this again.' }
        $funnel = $true
    }
    Write-Host ''
    Write-Host 'Relay:' -NoNewline; Write-Host " $baseUrl" -ForegroundColor Green
    if (-not $Local) { Write-Host 'Connector URL for Claude:' -NoNewline; Write-Host " $baseUrl/mcp" -ForegroundColor Green }
    Write-Host ''
    Invoke-Uv run relay-api
}
finally {
    Pop-Location
    if ($funnel) { & $ts funnel --https=443 off }
    Write-Host 'Relay stopped.'
}
