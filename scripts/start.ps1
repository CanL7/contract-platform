$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)

$docker = (Get-Command docker -ErrorAction SilentlyContinue).Source
if (-not $docker) {
    $docker = Join-Path ${env:ProgramFiles} 'Docker\Docker\resources\bin\docker.exe'
}
if (-not (Test-Path $docker)) {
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

& $docker compose up -d --build
if ($LASTEXITCODE -ne 0) {
    throw 'docker compose up failed.'
}

Write-Host 'Waiting for health check...'
$ready = $false
for ($i = 0; $i -lt 60; $i++) {
    try {
        $response = Invoke-WebRequest -UseBasicParsing 'http://127.0.0.1:8100/api/health' -TimeoutSec 2
        if ($response.StatusCode -eq 200) {
            $ready = $true
            break
        }
    } catch {
    }
    Start-Sleep -Seconds 1
}
if (-not $ready) {
    throw 'Service not healthy within 60s. Run: docker compose logs app'
}
Write-Host 'Service is up: http://localhost:8100'
