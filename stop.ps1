$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath($PSScriptRoot)
$processFile = Join-Path $projectRoot '.local/processes.json'
if (-not (Test-Path -LiteralPath $processFile)) { Write-Output 'No startup-script processes recorded.'; return }
$recorded = Get-Content -LiteralPath $processFile -Raw | ConvertFrom-Json
foreach ($property in $recorded.PSObject.Properties) {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId = $($property.Value)" -ErrorAction SilentlyContinue
    # Verify ownership before stopping a reused PID.
    if ($process -and $process.CommandLine -and $process.CommandLine.Contains($projectRoot) -and $process.Name -in @('python.exe', 'node.exe')) {
        Stop-Process -Id $process.ProcessId
        Write-Output ('Stopped ' + $property.Name + '.')
    }
}
Remove-Item -LiteralPath $processFile
