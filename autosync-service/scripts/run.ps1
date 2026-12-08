# Start the autosync service (http://127.0.0.1:11488 by default).
$ErrorActionPreference = 'Stop'
$ServiceDir = Split-Path -Parent $PSScriptRoot
$VenvPython = Join-Path $ServiceDir '.venv\Scripts\python.exe'
if (-not (Test-Path $VenvPython)) { throw 'Service non installé : lance d''abord scripts\install.ps1' }
$env:PYTHONIOENCODING = 'utf-8'
Push-Location $ServiceDir
try { & $VenvPython -m autosync.server } finally { Pop-Location }
