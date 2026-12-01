# Starts a temporary public tunnel and the connection-test server.
# Synthetic data only. Close this window (or press Ctrl+C) to shut both down.
# Requires: uv (or `python -m uv`) and cloudflared on PATH.

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$port = 8765
$logDir = Join-Path $root 'var'
New-Item -ItemType Directory -Force $logDir | Out-Null
$tunnelLog = Join-Path $logDir 'tunnel.log'
if (Test-Path $tunnelLog) { Remove-Item $tunnelLog }

# A fresh secret path for every session. Anyone without it gets 404.
$bytes = New-Object byte[] 24
[Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
$token = [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')

Write-Host 'Starting tunnel...'
$tunnel = Start-Process cloudflared -ArgumentList @('tunnel', '--no-autoupdate', '--url', "http://127.0.0.1:$port") `
    -RedirectStandardError $tunnelLog -PassThru -WindowStyle Hidden

$publicHost = $null
for ($i = 0; $i -lt 60 -and -not $publicHost; $i++) {
    Start-Sleep -Seconds 1
    if (Test-Path $tunnelLog) {
        $m = Select-String -Path $tunnelLog -Pattern 'https://([a-z0-9-]+\.trycloudflare\.com)' | Select-Object -First 1
        if ($m) { $publicHost = $m.Matches[0].Groups[1].Value }
    }
}
if (-not $publicHost) {
    Stop-Process -Id $tunnel.Id -ErrorAction SilentlyContinue
    throw "Tunnel did not start. See $tunnelLog"
}

$env:RELAY_TEST_TOKEN = $token
$env:RELAY_PUBLIC_HOST = $publicHost
$env:RELAY_PORT = "$port"

Write-Host ''
Write-Host "Connector URL to paste into Claude (share only with your test partner):"
Write-Host "  https://$publicHost/$token/mcp" -ForegroundColor Green
Write-Host ''

try {
    Push-Location $root
    if (Get-Command uv -ErrorAction SilentlyContinue) { uv run relay-conntest } else { python -m uv run relay-conntest }
}
finally {
    Pop-Location
    Stop-Process -Id $tunnel.Id -ErrorAction SilentlyContinue
    Write-Host 'Tunnel stopped.'
}
