$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

& ".\.venv\Scripts\pyinstaller.exe" --noconfirm --clean --distpath . "IGNOU_Book_Downloader.spec"

if (Test-Path ".\build") {
    Remove-Item -Recurse -Force ".\build"
}

Write-Host "Built executable:"
Get-Item ".\IGNOU_Book_Downloader.exe" | Select-Object Name, Length, LastWriteTime
