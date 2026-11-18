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

function Get-DotEnvValue {
    param([string]$Name, [string]$Default)
    if (-not (Test-Path '.env')) {
        return $Default
    }
    foreach ($line in Get-Content '.env') {
        if ($line -match ('^\s*' + [regex]::Escape($Name) + '\s*=\s*(.*?)\s*$')) {
            return $Matches[1]
        }
    }
    return $Default
}

$docker = Get-DockerExecutable
if (-not $docker) {
    throw 'docker.exe not found. Install Docker Desktop and restart the terminal.'
}

& $docker compose version *> $null
if ($LASTEXITCODE -ne 0) {
    throw 'Docker Compose is not available. Start Docker Desktop first.'
}

if (-not (Test-Path '.env')) {
    Copy-Item '.env.example' '.env'
    Write-Host '.env created. Fill DEEPSEEK_API_KEY if needed; leave empty for local Ollama.'
}

$port = Get-DotEnvValue -Name 'PORT' -Default '8100'
if ($port -notmatch '^\d+$' -or [int]$port -lt 1 -or [int]$port -gt 65535) {
    throw "Invalid PORT in .env: $port"
}

& $docker compose up -d --build
if ($LASTEXITCODE -ne 0) {
    throw 'docker compose up failed.'
}

$cid = (& $docker compose ps -q app).Trim()
if ($LASTEXITCODE -ne 0 -or -not $cid) {
    throw 'App container not found after compose up.'
}
$cid = ($cid -split "`n")[0].Trim()

Write-Host 'Waiting for container health check...'
$ready = $false
for ($i = 0; $i -lt 60; $i++) {
    $status = (& $docker inspect --format '{{.State.Health.Status}}' $cid 2>$null).Trim()
    if ($status -eq 'healthy') {
        $ready = $true
        break
    }
    Start-Sleep -Seconds 1
}
if (-not $ready) {
    throw 'Service not healthy within 60s. Run: docker compose logs app'
}
Write-Host "Service is up: http://localhost:$port"
