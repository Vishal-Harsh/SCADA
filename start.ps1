param([switch]$Install, [switch]$Optimized)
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
Push-Location $backendRoot
try {
    & $python -m app.deployment
    if ($LASTEXITCODE -ne 0) { throw 'Configuration is incomplete. Correct the settings listed above before starting.' }
} finally { Pop-Location }
if ($Optimized) {
    Push-Location $frontendRoot
    try {
        & npm.cmd run build -- --webpack
        if ($LASTEXITCODE -ne 0) { throw 'Optimized frontend compilation failed. No servers were started.' }
    } finally { Pop-Location }
}
$backendArguments = @('-m', 'uvicorn', 'app.main:app', '--app-dir', ('"' + $backendRoot + '"'), '--http', 'h11', '--host', '127.0.0.1', '--port', '8000')
$backendProcess = Start-Process -FilePath $python -ArgumentList $backendArguments -WorkingDirectory $backendRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $runtimeDirectory 'backend.log') -RedirectStandardError (Join-Path $runtimeDirectory 'backend-error.log')
$nextBinary = Join-Path $frontendRoot 'node_modules/next/dist/bin/next'
$frontendMode = if ($Optimized) { 'start' } else { 'dev' }
try {
    $frontendProcess = Start-Process -FilePath (Get-Command node.exe).Source -ArgumentList @(('"' + $nextBinary + '"'), $frontendMode, '--hostname', '127.0.0.1', '--port', '3000') -WorkingDirectory $frontendRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $runtimeDirectory 'frontend.log') -RedirectStandardError (Join-Path $runtimeDirectory 'frontend-error.log')
} catch {
    if (-not $backendProcess.HasExited) { Stop-Process -Id $backendProcess.Id }
    throw
}
@{ backend = $backendProcess.Id; frontend = $frontendProcess.Id } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $runtimeDirectory 'processes.json')

$apiReady = $false
$webReady = $false
for ($attempt = 0; $attempt -lt 40; $attempt++) {
    try { $health = Invoke-RestMethod 'http://127.0.0.1:8000/health' -TimeoutSec 2; $apiReady = $health.status -eq 'ok' } catch { }
    try { $webReady = (Invoke-WebRequest 'http://127.0.0.1:3000' -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200 } catch { }
    if ($apiReady -and $webReady) { break }
    if ($backendProcess.HasExited -or $frontendProcess.HasExited) { break }
    Start-Sleep -Seconds 1
}
if (-not $apiReady -or -not $webReady) {
    & (Join-Path $projectRoot 'stop.ps1')
    throw 'The application did not become ready. Inspect .local/backend-error.log and .local/frontend-error.log. Startup processes were stopped.'
}
if ($Optimized) { Write-Output 'Optimized local preview: the Next.js development toolbar is disabled. This does not configure public hosting or real equipment.' }
Write-Output 'Open http://127.0.0.1:3000'
if (($env:AUTH_MODE -eq 'local' -or -not $env:AUTH_MODE) -and $env:SCADA_ADMIN_PASSWORD -eq $demo.SCADA_ADMIN_PASSWORD) {
    Write-Output ('Local demo login: ' + $demo.SCADA_ADMIN_USERNAME + ' / ' + $demo.SCADA_ADMIN_PASSWORD)
}
Write-Output 'Stop the application with ./stop.ps1. Logs are in .local/.'
