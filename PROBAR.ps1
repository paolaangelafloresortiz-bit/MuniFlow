Set-Location $PSScriptRoot

$pruebas = Join-Path $PSScriptRoot "instance\pruebas-$(Get-Date -Format yyyyMMdd-HHmmss)"

& "$PSScriptRoot\.venv\Scripts\python.exe" -m pytest tests -v -p no:cacheprovider --basetemp="$pruebas" --tb=short

exit $LASTEXITCODE
