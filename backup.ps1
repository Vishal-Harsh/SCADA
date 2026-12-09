param([string]$Destination, [switch]$Verify, [switch]$LocalDemo)
$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath($PSScriptRoot)
if (-not $Destination) { $Destination = Join-Path $projectRoot '.local/backups' }
$python = Join-Path $projectRoot 'backend/.venv/Scripts/python.exe'
$arguments = @('-m','app.maintenance')
$environmentFile = Join-Path $projectRoot '.env'
if (Test-Path -LiteralPath $environmentFile) { $arguments += @('--env-file',$environmentFile) }
$arguments += @('backup','--directory',$Destination)
if ($Verify) { $arguments += '--verify' }
if ($LocalDemo) { $arguments += '--local-demo' }
Push-Location (Join-Path $projectRoot 'backend')
try {
    & $python @arguments
    if ($LASTEXITCODE -ne 0) { throw 'Backup or restore verification failed. Review database access, destination permissions and backup size limits.' }
} finally { Pop-Location }
