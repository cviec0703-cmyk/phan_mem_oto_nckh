$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { throw "Project interpreter not found: $python" }

$env:DJANGO_SETTINGS_MODULE = 'vehicle_management.driver_settings'
& $python (Join-Path $projectRoot 'manage.py') runserver '0.0.0.0:8001'
if ($LASTEXITCODE -ne 0) { throw "Driver server exited with code $LASTEXITCODE." }
