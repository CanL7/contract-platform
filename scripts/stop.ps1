$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)

$docker = (Get-Command docker -ErrorAction SilentlyContinue).Source
if (-not $docker) {
    $docker = Join-Path ${env:ProgramFiles} 'Docker\Docker\resources\bin\docker.exe'
}
if (-not (Test-Path $docker)) {
    throw 'docker.exe not found. Install Docker Desktop and restart the terminal.'
}

& $docker compose down
