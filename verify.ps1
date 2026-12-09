param([switch]$Postgres, [switch]$Containers, [switch]$SkipFrontendBuild)
$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath($PSScriptRoot)
$backendRoot = Join-Path $projectRoot 'backend'
$frontendRoot = Join-Path $projectRoot 'frontend'
$reportDirectory = Join-Path $projectRoot '.local/verification'
New-Item -ItemType Directory -Path $reportDirectory -Force | Out-Null
$python = Join-Path $backendRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Install the project dependencies first with ./start.ps1 -Install, then stop the application.' }
$checks = [Collections.Generic.List[object]]::new()

function Invoke-ProjectCheck {
    param([string]$Name, [string]$Executable, [string[]]$Arguments, [string]$Directory)
    $log = Join-Path $reportDirectory ($Name + '.log')
    $started = Get-Date
    Push-Location $Directory
    try {
        & $Executable @Arguments *> $log
        $code = $LASTEXITCODE
        $status = if ($code -eq 0) { 'passed' } else { 'failed' }
    } catch {
        # Never print command exceptions that might contain connection settings.
        'The check could not run. Confirm its dependencies and execution permissions.' | Set-Content -LiteralPath $log
        $code = 1; $status = 'failed'
    } finally { Pop-Location }
    $checks.Add([PSCustomObject]@{ name=$Name; status=$status; exit_code=$code; seconds=[math]::Round(((Get-Date)-$started).TotalSeconds,2); log=[IO.Path]::GetFileName($log) })
    Write-Output ($Name + ': ' + $status)
}

# Isolate tests from production data, notification receivers and collectors.
$isolatedKeys = @('DATABASE_URL','TEST_DATABASE_URL','ALARM_WEBHOOK_URL','ALARM_WEBHOOK_SECRET','OTEL_EXPORTER_OTLP_ENDPOINT','OTEL_EXPORTER_OTLP_TRACES_ENDPOINT','OTEL_EXPORTER_OTLP_METRICS_ENDPOINT','EQUIPMENT_CONFIG_FILE','APP_ENV','AUTH_MODE','TELEMETRY_MODE')
$previous = @{}
foreach ($key in $isolatedKeys) { $previous[$key]=[Environment]::GetEnvironmentVariable($key); Remove-Item -LiteralPath ('Env:' + $key) -ErrorAction SilentlyContinue }
try {
    Invoke-ProjectCheck 'backend-tests' $python @('-m','unittest','discover','-s','tests','-q') $backendRoot
    Invoke-ProjectCheck 'backend-dependencies' $python @('-m','pip','check') $backendRoot
    if ($Postgres -and $previous['TEST_DATABASE_URL']) {
        $env:TEST_DATABASE_URL=$previous['TEST_DATABASE_URL']
        Invoke-ProjectCheck 'postgresql-tests' $python @('-m','unittest','discover','-s','tests','-q') $backendRoot
        Remove-Item Env:TEST_DATABASE_URL
    } else {
        $checks.Add([PSCustomObject]@{ name='postgresql-tests'; status='pending'; reason='Supply a working TEST_DATABASE_URL and run ./verify.ps1 -Postgres. Each test uses its own random schema.' })
    }
} finally {
    foreach ($key in $isolatedKeys) {
        if ($null -eq $previous[$key]) { Remove-Item -LiteralPath ('Env:' + $key) -ErrorAction SilentlyContinue }
        else { [Environment]::SetEnvironmentVariable($key,$previous[$key],'Process') }
    }
}
Invoke-ProjectCheck 'frontend-lint' (Get-Command npm.cmd).Source @('run','lint') $frontendRoot
Invoke-ProjectCheck 'frontend-format' (Get-Command npm.cmd).Source @('run','format:check') $frontendRoot
if (-not $SkipFrontendBuild) {
    Invoke-ProjectCheck 'frontend-build' (Get-Command npm.cmd).Source @('run','build','--','--webpack') $frontendRoot
}
else { $checks.Add([PSCustomObject]@{ name='frontend-build'; status='skipped'; reason='Skipped explicitly with -SkipFrontendBuild.' }) }
if ($Containers -and (Get-Command docker -ErrorAction SilentlyContinue)) {
    Invoke-ProjectCheck 'backend-image' (Get-Command docker).Source @('build','-t','equipment-backend:verification','./backend') $projectRoot
    Invoke-ProjectCheck 'frontend-image' (Get-Command docker).Source @('build','-t','equipment-frontend:verification','./frontend') $projectRoot
} else {
    $checks.Add([PSCustomObject]@{name='container-builds';status='pending';reason='Run ./verify.ps1 -Containers on a machine with Docker available.'})
}
$checks.Add([PSCustomObject]@{name='hosted-integrations';status='pending';reason='Hosting, DNS/TLS, organisational sign-in, off-site backups and alert destinations require selected accounts and integration checks.'})
$report = [PSCustomObject]@{ generated_at_utc=[DateTime]::UtcNow.ToString('o'); checks=$checks; failures=@($checks | Where-Object status -eq 'failed').Count; pending=@($checks | Where-Object status -eq 'pending').Count }
$report | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $reportDirectory 'report.json') -Encoding utf8
Write-Output 'Verification report: .local/verification/report.json'
if ($report.failures -gt 0) { exit 1 }
