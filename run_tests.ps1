$ErrorActionPreference = "Stop"
$env:ANKI_BUILDER_ENV = "test"
$env:ANKI_BUILDER_ENV_FILE = "$PSScriptRoot\.env.test"
Set-Location $PSScriptRoot
uv run --group dev python -m coverage run -m unittest discover -s tests -t . -v
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
uv run --group dev python -m coverage report -m
exit $LASTEXITCODE
