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
            $value = $Matches[1].Trim() -replace '\s+#.*$', ''
            $value = $value.Trim()
            if ($value.Length -ge 2 -and
                (($value.StartsWith("'") -and $value.EndsWith("'")) -or
                 ($value.StartsWith('"') -and $value.EndsWith('"')))) {
                $value = $value.Substring(1, $value.Length - 2)
            }
            return $value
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

$cidLines = @(& $docker compose ps -q app)
if ($LASTEXITCODE -ne 0) {
    throw 'docker compose ps failed.'
}
$cids = @($cidLines | ForEach-Object { $_.Trim() } | Where-Object { $_ })
if ($cids.Count -eq 0) {
    throw 'App container not found after compose up.'
}
$cid = $cids[0]

Write-Host 'Waiting for container health check...'
$ready = $false
for ($i = 0; $i -lt 60; $i++) {
    $rawStatus = & $docker inspect --format '{{.State.Health.Status}}' $cid 2>$null
    if ($LASTEXITCODE -eq 0 -and $rawStatus) {
        $status = @($rawStatus | ForEach-Object { $_.Trim() } | Where-Object { $_ })[0]
        if ($status -eq 'healthy') {
            $ready = $true
            break
        }
    }
    Start-Sleep -Seconds 1
}
if (-not $ready) {
    throw 'Service not healthy within 60s. Run: docker compose logs app'
}
Write-Host "Service is up: http://localhost:$port"
