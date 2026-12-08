# Remove Stremio Autosync for this Windows user (see README.md).
#
#   powershell -ExecutionPolicy Bypass -File uninstall.ps1 [-KeepData]
#
# Removes the Start menu and Desktop shortcuts and the install folder. -KeepData
# keeps data\ (cache, results) and logs\. Leaves Stremio, Python, git, ffmpeg and
# GitHub CLI installed, and the hosts file as it is.
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'StremioAutosync'),
    [switch]$KeepData,
    [switch]$Yes
)
$ErrorActionPreference = 'Stop'

$Running = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.CommandLine -match 'autosync\.launcher' }
if ($Running) { throw ('Stremio Autosync tourne encore (PID ' + (($Running | ForEach-Object ProcessId) -join ', ') + ') : ferme Stremio, puis relance.') }

$Shortcuts = @(
    (Join-Path ([Environment]::GetFolderPath('Programs')) 'Stremio Autosync.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Desktop')) 'Stremio Autosync.lnk')
)
$What = if ($KeepData) { "$InstallDir (sauf data et logs)" } else { "$InstallDir (tout, cache et journaux compris)" }
Write-Host "A supprimer definitivement : $What, et les raccourcis Stremio Autosync."
if (-not $Yes) {
    $Answer = Read-Host 'Confirmer ? (o/N)'
    if ($Answer -notmatch '^[oOyY]') { Write-Host 'Rien n''a ete supprime.'; exit 1 }
}
foreach ($Path in $Shortcuts) { if (Test-Path $Path) { Remove-Item -Force $Path; Write-Host "supprime : $Path" } }
if (Test-Path $InstallDir) {
    if ($KeepData) {
        Get-ChildItem -Force $InstallDir | Where-Object { $_.Name -notin @('data', 'logs') } | Remove-Item -Recurse -Force
    } else {
        Remove-Item -Recurse -Force $InstallDir
    }
    Write-Host "supprime : $What"
}
Write-Host 'Desinstallation terminee.' -ForegroundColor Green
