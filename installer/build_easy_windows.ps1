# Build the one-file Windows app: installer\dist\NBT-Easy-Installer.exe
# The Easy Installer downloads the official release at runtime, so there is NO payload to bundle (unlike
# build_windows.ps1). Needs a venv with pyinstaller + paramiko:
#   python -m venv build\installer-venv; build\installer-venv\Scripts\python -m pip install pyinstaller "paramiko>=3.4,<4"
param([string]$Python = "$PSScriptRoot\..\build\installer-venv\Scripts\python.exe")
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    & $Python -m PyInstaller --noconfirm --clean --onefile --windowed --name NBT-Easy-Installer `
        --distpath dist --workpath build --specpath build "$PSScriptRoot\nbt_easy.py"
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed' }
    # whoever gets the app gets the license and the notices with it (LICENSE, "Notices")
    Copy-Item "$PSScriptRoot\..\LICENSE", "$PSScriptRoot\..\NOTICE.md" dist
    Get-Item dist\NBT-Easy-Installer.exe | Select-Object Name, Length
} finally { Pop-Location }
