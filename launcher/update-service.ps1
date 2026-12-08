# Update the Stremio Autosync service (code and pinned dependencies) from the
# fork's branch. The web UI updates itself at each start; the service does not.
#
#   powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\StremioAutosync\app\launcher\update-service.ps1"
#
# Close Stremio first. See README.md.
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'StremioAutosync')
)
$ErrorActionPreference = 'Stop'
$App = Join-Path $InstallDir 'app'
$ServiceDir = Join-Path $App 'autosync-service'
$VenvPython = Join-Path $InstallDir 'venv\Scripts\python.exe'
if (-not (Test-Path (Join-Path $App '.git')) -or -not (Test-Path $VenvPython)) { throw "Pas d'installation dans $InstallDir : lance d'abord install.ps1." }

$Running = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.CommandLine -match 'autosync\.launcher' }
if ($Running) { throw ('Stremio Autosync tourne encore (PID ' + (($Running | ForEach-Object ProcessId) -join ', ') + ') : ferme Stremio, puis relance.') }

# The branch is rebased on upstream every day and force-pushed: no pull, a reset to
# the fetched branch. app\ is a deployment copy, so local changes are refused.
$Dirty = (& git -C $App status --porcelain --untracked-files=no) -join "`n"
if ($Dirty) { throw "Modifications locales dans $App : annule-les (git -C `"$App`" checkout -- .), puis relance.`n$Dirty" }
$Branch = (& git -C $App rev-parse --abbrev-ref HEAD) -join ''
$Before = (& git -C $App rev-parse --short HEAD) -join ''
& git -C $App fetch --quiet origin $Branch
if ($LASTEXITCODE -ne 0) { throw "git fetch a echoue (connexion ?)." }
& git -C $App reset --quiet --hard FETCH_HEAD
if ($LASTEXITCODE -ne 0) { throw 'git reset a echoue.' }
$After = (& git -C $App rev-parse --short HEAD) -join ''
& $VenvPython -m pip install --disable-pip-version-check --quiet --require-hashes --only-binary=:all: -r (Join-Path $ServiceDir 'requirements.lock')
if ($LASTEXITCODE -ne 0) { throw 'Installation des dependances Python echouee.' }
Push-Location $ServiceDir
try { $Api = (& $VenvPython -c 'from autosync.config import API_VERSION, VERSION; print(''version %s, API %s'' % (VERSION, API_VERSION))') -join '' } finally { Pop-Location }
if ($Before -eq $After) { Write-Host "Service deja a jour ($After, $Api)." -ForegroundColor Green }
else {
    Write-Host "Service mis a jour : $Before -> $After ($Api)." -ForegroundColor Green
    & git -C $App log -n 15 --format='  %h %s' "$Before..$After" -- autosync-service launcher
}
