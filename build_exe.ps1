# Build the standalone Windows executable: dist\EE471LoadFlow.exe
# Run from the project folder:  powershell -ExecutionPolicy Bypass -File build_exe.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$py = ".\.venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }

& $py -m PyInstaller --noconfirm --clean --onefile --windowed `
    --name EE471LoadFlow `
    --add-data "cases\json;cases\json" `
    --add-data "cases\excel;cases\excel" `
    --exclude-module tkinter --exclude-module matplotlib --exclude-module pandas `
    --exclude-module PySide6.QtNetwork --exclude-module PySide6.QtQml --exclude-module PySide6.QtQuick `
    --exclude-module PySide6.QtPdf --exclude-module PySide6.QtSvg `
    main.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

# copy the exe to the repository root so it is committed with the source
Copy-Item -Force dist\EE471LoadFlow.exe .\EE471LoadFlow.exe
Get-Item .\EE471LoadFlow.exe | Select-Object Name, @{n = "MB"; e = { [math]::Round($_.Length / 1MB, 1) } }
