param([switch]$Install)
$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath($PSScriptRoot)
$backendRoot = Join-Path $projectRoot 'backend'
$frontendRoot = Join-Path $projectRoot 'frontend'
$runtimeDirectory = Join-Path $projectRoot '.local'
New-Item -ItemType Directory -Path $runtimeDirectory -Force | Out-Null

# Environment values are data, never evaluated as PowerShell commands.
$environmentFile = Join-Path $projectRoot '.env'
if (Test-Path -LiteralPath $environmentFile) {
    foreach ($line in Get-Content -LiteralPath $environmentFile) {
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$') {
            [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2].Trim().Trim('"').Trim("'"), 'Process')
        }
    }
}

$demoFile = Join-Path $runtimeDirectory 'demo-settings.json'
if (-not (Test-Path -LiteralPath $demoFile)) {
    @{
        SCADA_AUTH_SECRET = ([guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N'))
        SCADA_ADMIN_USERNAME = 'admin'
        SCADA_ADMIN_PASSWORD = 'PumpDemo2026!'
        SCADA_OPERATOR_USERNAME = 'operator'
        SCADA_OPERATOR_PASSWORD = 'OperatorDemo2026!'
        SCADA_VIEWER_USERNAME = 'viewer'
        SCADA_VIEWER_PASSWORD = 'ViewerDemo2026!'
        INGESTION_API_KEY = ([guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N'))
    } | ConvertTo-Json | Set-Content -LiteralPath $demoFile -Encoding utf8
}
$demo = Get-Content -LiteralPath $demoFile -Raw | ConvertFrom-Json
foreach ($property in $demo.PSObject.Properties) {
    if (-not [Environment]::GetEnvironmentVariable($property.Name) -and $env:APP_ENV -ne 'production') {
        [Environment]::SetEnvironmentVariable($property.Name, $property.Value, 'Process')
    }
}

$python = Join-Path $backendRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    & python -m venv (Join-Path $backendRoot '.venv')
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.12 or newer is required.' }
    $Install = $true
}
& $python -c 'import fastapi, sqlalchemy, jwt; import importlib.util; assert importlib.util.find_spec("psycopg")'
if ($LASTEXITCODE -ne 0) { $Install = $true }
if ($Install) {
    & $python -m pip install -r (Join-Path $backendRoot 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw 'Backend dependency installation failed.' }
}
if ($Install -or -not (Test-Path -LiteralPath (Join-Path $frontendRoot 'node_modules/next/dist/bin/next'))) {
    Push-Location $frontendRoot
    try { & npm.cmd ci; if ($LASTEXITCODE -ne 0) { throw 'Frontend dependency installation failed.' } }
    finally { Pop-Location }
}
foreach ($port in @(8000, 3000)) {
    if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
        throw "Port $port is already in use. Stop the existing app first, then run this script again."
    }
}
$backendArguments = @('-m', 'uvicorn', 'app.main:app', '--app-dir', ('"' + $backendRoot + '"'), '--http', 'h11', '--host', '127.0.0.1', '--port', '8000')
$backendProcess = Start-Process -FilePath $python -ArgumentList $backendArguments -WorkingDirectory $backendRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $runtimeDirectory 'backend.log') -RedirectStandardError (Join-Path $runtimeDirectory 'backend-error.log')
$nextBinary = Join-Path $frontendRoot 'node_modules/next/dist/bin/next'
$frontendProcess = Start-Process -FilePath (Get-Command node.exe).Source -ArgumentList @(('"' + $nextBinary + '"'), 'dev', '--hostname', '127.0.0.1', '--port', '3000') -WorkingDirectory $frontendRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $runtimeDirectory 'frontend.log') -RedirectStandardError (Join-Path $runtimeDirectory 'frontend-error.log')
@{ backend = $backendProcess.Id; frontend = $frontendProcess.Id } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $runtimeDirectory 'processes.json')

$apiReady = $false
for ($attempt = 0; $attempt -lt 40; $attempt++) {
    try { $health = Invoke-RestMethod 'http://127.0.0.1:8000/health' -TimeoutSec 2; if ($health.status -eq 'ok') { $apiReady = $true; break } } catch { }
    if ($backendProcess.HasExited) { break }
    Start-Sleep -Seconds 1
}
if (-not $apiReady) { throw 'Backend did not become ready. Read .local/backend-error.log; stop processes with ./stop.ps1.' }
Write-Output 'Open http://127.0.0.1:3000'
if (($env:AUTH_MODE -eq 'local' -or -not $env:AUTH_MODE) -and $env:SCADA_ADMIN_PASSWORD -eq $demo.SCADA_ADMIN_PASSWORD) {
    Write-Output ('Local demo login: ' + $demo.SCADA_ADMIN_USERNAME + ' / ' + $demo.SCADA_ADMIN_PASSWORD)
}
Write-Output 'Stop the application with ./stop.ps1. Logs are in .local/.'
