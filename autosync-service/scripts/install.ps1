# Install the autosync service on Windows: Python venv, dependencies, alass.
# Run from any folder:  powershell -ExecutionPolicy Bypass -File autosync-service\scripts\install.ps1
$ErrorActionPreference = 'Stop'
$ServiceDir = Split-Path -Parent $PSScriptRoot
$BinDir = Join-Path $ServiceDir 'bin'
$Venv = Join-Path $ServiceDir '.venv'

$AlassUrl = 'https://github.com/kaegi/alass/releases/download/v2.0.0/alass-windows64.zip'
$AlassSha256 = 'e81a72f97f592910e909a2352d6b8c0de0801c51ac1383bad4ebf3f2ecdd2fd8'

Write-Host '== Python'
$Python = Get-Command py -ErrorAction SilentlyContinue
if (-not $Python) { $Python = Get-Command python -ErrorAction SilentlyContinue }
if (-not $Python) { throw 'Python 3.11+ introuvable. Installe-le : winget install Python.Python.3.12' }
if (-not (Test-Path (Join-Path $Venv 'Scripts\python.exe'))) {
    & $Python.Source -m venv $Venv
}
$VenvPython = Join-Path $Venv 'Scripts\python.exe'
& $VenvPython -m pip install --disable-pip-version-check -q -r (Join-Path $ServiceDir 'requirements.txt')

Write-Host '== ffmpeg'
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue) -or -not (Get-Command ffprobe -ErrorAction SilentlyContinue)) {
    throw 'ffmpeg/ffprobe introuvables dans le PATH. Installe-les : winget install Gyan.FFmpeg'
}
(& ffmpeg -version | Select-Object -First 1)

Write-Host '== alass'
New-Item -ItemType Directory -Force $BinDir | Out-Null
$AlassExe = Join-Path $BinDir 'alass-cli.exe'
if (-not (Test-Path $AlassExe)) {
    $Temp = Join-Path ([IO.Path]::GetTempPath()) ("alass-" + [guid]::NewGuid())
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
                [IO.Compression.ZipFileExtensions]::ExtractToFile($Entry, (Join-Path $BinDir $Name), $true)
            }
        } finally { $Archive.Dispose() }
    } finally { Remove-Item -Recurse -Force $Temp }
}
(& $AlassExe --version)
Write-Host 'Installation terminée.'
