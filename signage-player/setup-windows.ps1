param([switch]$NoAutostart)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
py -3 -m venv .venv
if ($LASTEXITCODE -ne 0) { throw 'Python-Umgebung konnte nicht erstellt werden.' }
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
& $python -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'Installation fehlgeschlagen.' }
& $python player.py --pair
if ($LASTEXITCODE -ne 0) { throw 'Kopplung fehlgeschlagen.' }
if (-not $NoAutostart) {
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Startup')) 'TAKT Signage.lnk'))
    $shortcut.TargetPath = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
    $shortcut.Arguments = '"' + (Join-Path $PSScriptRoot 'player.py') + '"'
    $shortcut.WorkingDirectory = $PSScriptRoot
    $shortcut.Save()
}
Write-Host 'Start: .venv\Scripts\python.exe player.py (optional --windowed).'
