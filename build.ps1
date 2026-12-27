param([switch]$PublicRelease)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$env:QT_QPA_PLATFORM='offscreen'
$python = Join-Path $PSScriptRoot '.win\Scripts\python.exe'
if (!(Test-Path -LiteralPath $python)) { throw "Create .win environment first" }
New-Item -ItemType Directory -Force -Path build | Out-Null
& $python -c "from PySide6.QtWidgets import QApplication; from moments.style import logo; from PIL import Image; app=QApplication([]); logo(256).save('build/app.png'); Image.open('build/app.png').save('build/app.ico')"
if ($LASTEXITCODE) { throw "Icon generation failed" }
if ($PublicRelease) {
    & $python packaging\portable.py --public
} else {
    & $python packaging\portable.py
}
if ($LASTEXITCODE) { throw "Build failed" }
