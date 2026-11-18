$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)

function Get-DockerExecutable {
    $cmd = Get-Command docker -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source) {
        return $cmd.Source
    }
    $programFiles = $env:ProgramW6432
    if (-not $programFiles) {
        $programFiles = $env:ProgramFiles
    }
    if ($programFiles) {
        $candidate = Join-Path $programFiles 'Docker\Docker\resources\bin\docker.exe'
        if (Test-Path $candidate) {
            return $candidate
        }
    }
    return $null
}

$docker = Get-DockerExecutable
if (-not $docker) {
    throw 'docker.exe not found. Install Docker Desktop and restart the terminal.'
}

& $docker compose down
if ($LASTEXITCODE -ne 0) {
    throw 'docker compose down failed.'
}
