# Build the one-file Windows app: installer\dist\NBT-Easy-Installer.exe
# The Easy Installer downloads the official release at runtime, so there is NO payload to bundle (unlike
# build_windows.ps1). Needs a venv with pyinstaller + paramiko:
#   python -m venv build\installer-venv; build\installer-venv\Scripts\python -m pip install pyinstaller "paramiko>=3.4,<4"
param([string]$Python = "$PSScriptRoot\..\build\installer-venv\Scripts\python.exe")
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    # what Windows shows under Properties > Details
    $version = (Select-String -Path nbt_easy.py -Pattern "^VERSION = '([0-9A-Za-z.-]+)'").Matches[0].Groups[1].Value
    $numbers = @([regex]::Matches($version, '\d+') | ForEach-Object { $_.Value }) + '0', '0', '0', '0'
    New-Item -ItemType Directory -Force build | Out-Null
    @"
VSVersionInfo(
  ffi=FixedFileInfo(filevers=($($numbers[0..3] -join ', ')), prodvers=($($numbers[0..3] -join ', '))),
  kids=[StringFileInfo([StringTable('040904B0', [
    StringStruct('FileDescription', 'NBT Easy Installer (unofficial)'),
    StringStruct('ProductName', 'NBT Easy Installer'),
    StringStruct('FileVersion', '$version'), StringStruct('ProductVersion', '$version'),
    StringStruct('OriginalFilename', 'NBT-Easy-Installer.exe'),
    StringStruct('LegalCopyright', 'the NBT Android Auto contributors, PolyForm Noncommercial 1.0.0')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])])
"@ | Set-Content -Encoding ascii build\version.txt
    # whoever gets the app gets the license and the notices with it (LICENSE, "Notices"): they are in the .exe
    & $Python -m PyInstaller --noconfirm --clean --onefile --windowed --name NBT-Easy-Installer `
        --icon "$PSScriptRoot\easy.ico" --version-file "$PSScriptRoot\build\version.txt" `
        --add-data "$PSScriptRoot\..\LICENSE;." --add-data "$PSScriptRoot\..\NOTICE.md;." `
        --distpath dist --workpath build --specpath build "$PSScriptRoot\nbt_easy.py"
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed' }
    (Get-Item dist\NBT-Easy-Installer.exe).VersionInfo | Format-List FileDescription, FileVersion
    Get-Item dist\NBT-Easy-Installer.exe | Select-Object Name, Length
} finally { Pop-Location }
