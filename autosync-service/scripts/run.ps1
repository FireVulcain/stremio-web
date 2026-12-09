# Start the autosync service (http://127.0.0.1:11488 by default).
$ErrorActionPreference = 'Stop'
$ServiceDir = Split-Path -Parent $PSScriptRoot
$VenvPython = Join-Path $ServiceDir '.venv\Scripts\python.exe'
if (-not (Test-Path $VenvPython)) { throw 'Service non installé : lance d''abord scripts\install.ps1' }
$env:PYTHONIOENCODING = 'utf-8'
Push-Location $ServiceDir
# The service logs to stderr. Under Windows PowerShell 5.1, with 'Stop', a
# native program writing to stderr (redirected) raises NativeCommandError and
# ends the script: run it with 'Continue', and turn its stderr lines into
# plain text (no red error records), console or redirected alike.
$ErrorActionPreference = 'Continue'
try {
    & $VenvPython -m autosync.server 2>&1 | ForEach-Object {
        if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.Exception.Message } else { $_ }
    }
    $code = $LASTEXITCODE
} finally { Pop-Location }
exit $code
