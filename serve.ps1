$ErrorActionPreference = "Stop"

$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
Push-Location $PSScriptRoot
try {
    if (Test-Path -LiteralPath $venvPython) {
        & $venvPython -m proxy_pool serve @args
    } else {
        python -m proxy_pool serve @args
    }
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}

