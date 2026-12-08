# Install Stremio Autosync for this Windows user: a dedicated folder, out of the
# development clone, with everything the launcher needs, and a Start menu entry.
#
#   powershell -ExecutionPolicy Bypass -File install.ps1
#
# Run it again to repair an install (it keeps config.json and data). To update the
# service later: update-service.ps1. To remove: uninstall.ps1. See README.md.
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'StremioAutosync'),
    [string]$Repo = 'https://github.com/FireVulcain/stremio-web.git',
    [string]$Branch = 'autosync',
    [switch]$Desktop,
    [switch]$NoShortcut
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$AlassUrl = 'https://github.com/kaegi/alass/releases/download/v2.0.0/alass-windows64.zip'
$AlassSha256 = 'e81a72f97f592910e909a2352d6b8c0de0801c51ac1383bad4ebf3f2ecdd2fd8'
$App = Join-Path $InstallDir 'app'
$ServiceDir = Join-Path $App 'autosync-service'
$Venv = Join-Path $InstallDir 'venv'
$Bin = Join-Path $InstallDir 'bin'
$ConfigFile = Join-Path $InstallDir 'config.json'

function Step($Text) { Write-Host "== $Text" -ForegroundColor Cyan }

function Find-Tool($Name, [string[]]$Candidates) {
    $command = Get-Command $Name -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($command) { return $command.Source }
    foreach ($candidate in $Candidates) { if ($candidate -and (Test-Path $candidate)) { return $candidate } }
    return $null
}

function Install-WithWinget($Id, $Name) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw "$Name introuvable et winget absent. Installe $Name a la main, puis relance."
    }
    Write-Host "Installation de $Name avec winget ($Id)..."
    & winget install --id $Id --exact --source winget
    if ($LASTEXITCODE -ne 0) { throw "winget n'a pas installe $Name (code $LASTEXITCODE)." }
    # New PATH entries, without reopening the terminal.
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
}

if ($env:OS -ne 'Windows_NT') { throw 'Windows seulement.' }

Step 'Python 3.11+'
$Python = $null
foreach ($spec in @('-3.12', '-3.13', '-3.11')) {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $found = & py $spec -c 'import sys; print(sys.executable)' 2>$null
        if ($LASTEXITCODE -eq 0 -and $found) { $Python = $found.Trim(); break }
    }
}
if (-not $Python) {
    $command = Get-Command python -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($command) {
        & $command.Source -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>$null
        if ($LASTEXITCODE -eq 0) { $Python = $command.Source }
    }
}
if (-not $Python) { throw 'Python 3.11 ou plus introuvable. Installe-le : winget install Python.Python.3.12' }
Write-Host $Python

Step 'git'
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Install-WithWinget 'Git.Git' 'git' }

Step "Code du service ($Branch) dans $App"
New-Item -ItemType Directory -Force $InstallDir | Out-Null
if (-not (Test-Path (Join-Path $App '.git'))) {
    & git clone --quiet --filter=blob:none --no-checkout --branch $Branch $Repo $App
    if ($LASTEXITCODE -ne 0) { throw "git clone a echoue ($Repo, branche $Branch)." }
    & git -C $App sparse-checkout set --cone autosync-service launcher
    & git -C $App checkout --quiet $Branch
    if ($LASTEXITCODE -ne 0) { throw 'git checkout a echoue.' }
} else {
    Write-Host 'Deja present : garde tel quel (mise a jour : update-service.ps1).'
}
Write-Host ((& git -C $App log -1 --format='%h %s') -join '')

Step 'Environnement Python (dependances epinglees, avec empreintes)'
if (-not (Test-Path (Join-Path $Venv 'Scripts\python.exe'))) { & $Python -m venv $Venv }
$VenvPython = Join-Path $Venv 'Scripts\python.exe'
& $VenvPython -m pip install --disable-pip-version-check --quiet --require-hashes --only-binary=:all: -r (Join-Path $ServiceDir 'requirements.lock')
if ($LASTEXITCODE -ne 0) { throw 'Installation des dependances Python echouee.' }

Step 'alass (empreinte SHA-256 verifiee)'
New-Item -ItemType Directory -Force $Bin | Out-Null
$AlassExe = Join-Path $Bin 'alass-cli.exe'
if (-not (Test-Path $AlassExe)) {
    $Temp = Join-Path ([IO.Path]::GetTempPath()) ('alass-' + [guid]::NewGuid())
    New-Item -ItemType Directory $Temp | Out-Null
    try {
        $Zip = Join-Path $Temp 'alass-windows64.zip'
        Invoke-WebRequest -Uri $AlassUrl -OutFile $Zip -UseBasicParsing
        $Hash = (Get-FileHash $Zip -Algorithm SHA256).Hash.ToLower()
        if ($Hash -ne $AlassSha256) { throw "Empreinte SHA-256 inattendue pour alass : $Hash" }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $Archive = [IO.Compression.ZipFile]::OpenRead($Zip)
        try {
            foreach ($Name in 'alass-cli.exe', 'LICENSE.txt') {
                $Entry = $Archive.Entries | Where-Object { $_.FullName -eq "alass-windows64/bin/$Name" }
                [IO.Compression.ZipFileExtensions]::ExtractToFile($Entry, (Join-Path $Bin $Name), $true)
            }
        } finally { $Archive.Dispose() }
    } finally { Remove-Item -Recurse -Force $Temp }
}
Write-Host ((& $AlassExe --version) -join ' ')

Step 'ffmpeg et ffprobe'
$WingetLinks = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links'
$Ffmpeg = Find-Tool 'ffmpeg' @((Join-Path $WingetLinks 'ffmpeg.exe'))
if (-not $Ffmpeg) {
    Install-WithWinget 'Gyan.FFmpeg' 'ffmpeg'
    $Ffmpeg = Find-Tool 'ffmpeg' @((Join-Path $WingetLinks 'ffmpeg.exe'))
}
$Ffprobe = Find-Tool 'ffprobe' @((Join-Path (Split-Path $Ffmpeg) 'ffprobe.exe'), (Join-Path $WingetLinks 'ffprobe.exe'))
if (-not $Ffmpeg -or -not $Ffprobe) { throw 'ffmpeg ou ffprobe introuvable apres installation.' }
Write-Host $Ffmpeg

Step 'GitHub CLI (verification des attestations de l''interface)'
$GhCandidates = @((Join-Path $env:ProgramFiles 'GitHub CLI\gh.exe'), (Join-Path $env:LOCALAPPDATA 'Programs\GitHub CLI\gh.exe'))
$Gh = Find-Tool 'gh' $GhCandidates
if (-not $Gh) { Install-WithWinget 'GitHub.cli' 'GitHub CLI'; $Gh = Find-Tool 'gh' $GhCandidates }
if (-not $Gh) { throw 'gh introuvable apres installation.' }
Write-Host $Gh

Step 'Coquille Stremio'
$Shell = Join-Path $env:LOCALAPPDATA 'Programs\Stremio\stremio-shell-ng.exe'
if (Test-Path $ConfigFile) {
    $existing = Get-Content $ConfigFile -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($existing.shell -and (Test-Path $existing.shell)) { $Shell = $existing.shell }
}
if (-not (Test-Path $Shell)) { throw "stremio-shell-ng.exe introuvable ($Shell). Installe Stremio (stremio.com), puis relance." }
Write-Host $Shell

Step 'local.strem.io'
$Addresses = @()
try { $Addresses = [Net.Dns]::GetHostAddresses('local.strem.io') | ForEach-Object { $_.IPAddressToString } } catch { }
if ((($Addresses | Sort-Object -Unique) -join ',') -ne '127.0.0.1') {
    Write-Warning ("local.strem.io donne '" + ($Addresses -join ', ') + "' au lieu de 127.0.0.1 seulement. Ajoute la ligne '127.0.0.1 local.strem.io' a C:\Windows\System32\drivers\etc\hosts (en administrateur).")
} else { Write-Host '127.0.0.1' }

Step "Reglages ($ConfigFile)"
$Config = [ordered]@{}
if (Test-Path $ConfigFile) {
    $current = Get-Content $ConfigFile -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($property in $current.PSObject.Properties) { $Config[$property.Name] = $property.Value }
}
$Config['ffmpeg'] = $Ffmpeg
$Config['ffprobe'] = $Ffprobe
$Config['gh'] = $Gh
$Config['shell'] = $Shell
$Json = $Config | ConvertTo-Json
[IO.File]::WriteAllText($ConfigFile, $Json, (New-Object Text.UTF8Encoding $false))

Step 'Interface web (release latest, empreinte et attestation verifiees)'
Push-Location $ServiceDir
try {
    & $VenvPython -m autosync.launcher --home $InstallDir --update-ui
    if ($LASTEXITCODE -ne 0) { throw "Interface non installee (code $LASTEXITCODE). Journal : $InstallDir\logs\service.log" }
} finally { Pop-Location }
Write-Host ((Get-Content (Join-Path $InstallDir 'webui\current.txt')) -join '')

if (-not $NoShortcut) {
    Step 'Raccourci'
    $Shortcuts = @(Join-Path ([Environment]::GetFolderPath('Programs')) 'Stremio Autosync.lnk')
    if ($Desktop) { $Shortcuts += Join-Path ([Environment]::GetFolderPath('Desktop')) 'Stremio Autosync.lnk' }
    $WScript = New-Object -ComObject WScript.Shell
    foreach ($Path in $Shortcuts) {
        $Link = $WScript.CreateShortcut($Path)
        $Link.TargetPath = Join-Path $Venv 'Scripts\pythonw.exe'
        $Link.Arguments = "-m autosync.launcher --home `"$InstallDir`""
        $Link.WorkingDirectory = $ServiceDir
        $Link.IconLocation = "$Shell,0"
        $Link.Description = 'Stremio avec la synchro auto des sous-titres'
        $Link.Save()
        Write-Host $Path
    }
}

Write-Host ''
Write-Host "Installation terminee dans $InstallDir." -ForegroundColor Green
Write-Host 'Lance Stremio par le menu Demarrer : Stremio Autosync.'
