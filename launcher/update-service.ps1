# Update the Stremio Autosync service (code and pinned dependencies) from the
# fork's branch, then the web UI (release latest, same checks as at each start),
# so that a change of service API applies at the next start, not the one after.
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

# The web UI updates itself at each start, but in the background, applied at the
# next start: after a change of API the first start would serve an incompatible UI.
# Same update as install.ps1 (SHA-256 and attestation checked by the launcher).
Write-Host 'Interface web (release latest, empreinte et attestation verifiees)...'
Push-Location $ServiceDir
try {
    & $VenvPython -m autosync.launcher --home $InstallDir --update-ui
    $UiExit = $LASTEXITCODE
    # No quote in the Python code: Windows PowerShell 5.1 mangles them for native commands.
    $Ui = (& $VenvPython -c 'import sys; from pathlib import Path; from autosync import uiupdate; from autosync.config import API_VERSION; r = uiupdate.current_root(Path(sys.argv[1])); print(r.name if r else None, uiupdate.ui_api_version(r) if r else None, API_VERSION, sep=chr(124))' (Join-Path $InstallDir 'webui')) -join ''
} finally { Pop-Location }
$UiVersion, $UiApi, $ServiceApi = $Ui -split '\|'
if ($UiExit -ne 0 -or -not $UiVersion -or $UiVersion -eq 'None') { throw "Interface non installee (code $UiExit). Journal : $InstallDir\logs\service.log" }
if ($UiApi -ne 'None' -and $UiApi -ne $ServiceApi) {
    Write-Warning "Interface $UiVersion (API $UiApi) incompatible avec le service (API $ServiceApi) : la release n'est peut-etre pas encore publiee. Relance ce script une fois l'Action terminee. Detail : $InstallDir\logs\service.log"
} else { Write-Host "Interface : $UiVersion (API $UiApi)." -ForegroundColor Green }
