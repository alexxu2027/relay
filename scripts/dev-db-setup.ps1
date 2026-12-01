# Creates the local development databases for Relay. Safe to re-run.
# Needs PostgreSQL 17 installed locally and POSTGRES_SUPERUSER_PASSWORD in the repo's .env.
# Writes RELAY_DATABASE_URL and RELAY_TEST_DATABASE_URL to .env (never committed).

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$envFile = Join-Path $repo '.env'
$psql = 'C:\Program Files\PostgreSQL\17\bin\psql.exe'
if (-not (Test-Path $psql)) { throw "psql not found at $psql" }

$lines = if (Test-Path $envFile) { Get-Content $envFile } else { @() }
function Get-EnvValue($name) { ($lines | Where-Object { $_ -like "$name=*" } | Select-Object -First 1) -replace "^$name=", '' }

$super = Get-EnvValue 'POSTGRES_SUPERUSER_PASSWORD'
if (-not $super) { throw 'POSTGRES_SUPERUSER_PASSWORD missing from .env' }
$appPw = Get-EnvValue 'RELAY_DB_PASSWORD'
if (-not $appPw) {
    $b = New-Object byte[] 18
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
    $appPw = [Convert]::ToBase64String($b).Replace('+', 'A').Replace('/', 'B').TrimEnd('=')
    Add-Content $envFile "RELAY_DB_PASSWORD=$appPw" -Encoding ascii
}

$env:PGPASSWORD = $super
function Invoke-Sql($sql, $db = 'postgres') { & $psql -U postgres -h 127.0.0.1 -d $db -v ON_ERROR_STOP=1 -tAc $sql }

if (-not (Invoke-Sql "select 1 from pg_roles where rolname='relay'")) {
    Invoke-Sql "create role relay login password '$appPw'" | Out-Null
} else {
    Invoke-Sql "alter role relay password '$appPw'" | Out-Null
}
foreach ($db in 'relay', 'relay_test') {
    if (-not (Invoke-Sql "select 1 from pg_database where datname='$db'")) {
        Invoke-Sql "create database $db owner relay" | Out-Null
        Write-Host "Created database $db"
    }
}
Remove-Item Env:PGPASSWORD

$lines = Get-Content $envFile | Where-Object { $_ -notlike 'RELAY_DATABASE_URL=*' -and $_ -notlike 'RELAY_TEST_DATABASE_URL=*' }
$lines += "RELAY_DATABASE_URL=postgresql+psycopg://relay:$appPw@127.0.0.1:5432/relay"
$lines += "RELAY_TEST_DATABASE_URL=postgresql+psycopg://relay:$appPw@127.0.0.1:5432/relay_test"
Set-Content $envFile $lines -Encoding ascii
Write-Host 'Database URLs written to .env'
