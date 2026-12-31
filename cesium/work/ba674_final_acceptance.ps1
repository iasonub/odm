# Prepared only. Run after the root agent confirms the final replay has exited.
$ErrorActionPreference = 'Stop'
$taskRoot = 'D:\opendronemap\cesium'
$taskPython = 'D:\opendronemap\odm_win\venv\Scripts\python.exe'
$taskSession = 'ba674_final_20261114'
$taskStarted = [DateTime]::UtcNow.ToString('o')
Push-Location -LiteralPath $taskRoot
try {
    & $taskPython -B tools\ba_diagnostics.py --session $taskSession --output docs\ba674_diagnostics.json *> work\ba674_final_diagnostics.log
    $taskDiagnosticExit = $LASTEXITCODE
    & $taskPython -B tools\validate_geometry.py --session $taskSession --output docs\ba674_validation.json *> work\ba674_final_validation.log
    $taskValidationExit = $LASTEXITCODE
    $taskResult = [ordered]@{
        session = $taskSession
        started_at_utc = $taskStarted
        finished_at_utc = [DateTime]::UtcNow.ToString('o')
        diagnostics_exit_code = $taskDiagnosticExit
        validation_exit_code = $taskValidationExit
        diagnostics_exists = (Test-Path -LiteralPath 'docs\ba674_diagnostics.json')
        validation_exists = (Test-Path -LiteralPath 'docs\ba674_validation.json')
    }
    $taskJson = $taskResult | ConvertTo-Json
    $taskJson | Set-Content -LiteralPath 'work\ba674_final_acceptance_exit.json' -Encoding utf8
    Write-Output $taskJson
} finally {
    Pop-Location
}
