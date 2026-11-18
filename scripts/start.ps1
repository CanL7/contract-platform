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
            $value = $Matches[1].Trim()
            if ($value.Length -gt 0) {
                $first = $value.Substring(0, 1)
                if ($first -eq "'" -or $first -eq '"') {
                    $closing = $value.IndexOf($first, 1)
                    if ($closing -ge 0) {
                        return $value.Substring(1, $closing - 1)
                    }
                    return $value
                }
            }
            if ($value.StartsWith('#')) {
                return ''
            }
            return ($value -replace '\s+#.*$', '').Trim()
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
$oldNativePreference = $PSNativeCommandUseErrorActionPreference
$PSNativeCommandUseErrorActionPreference = $false
try {
    for ($i = 0; $i -lt 60; $i++) {
        $rawStatus = ''
        $inspectCode = 1
        try {
            $rawStatus = & $docker inspect --format '{{.State.Health.Status}}' $cid 2>$null
            $inspectCode = $LASTEXITCODE
        } catch {
            $rawStatus = $_.Exception.Message
            $inspectCode = 1
        }
        $rawText = (@($rawStatus) -join ' ').Trim()
        if ($inspectCode -ne 0) {
            throw "docker inspect failed (exit=$inspectCode, output='$rawText'). Run: docker inspect $cid"
        }
        $statuses = @($rawStatus | ForEach-Object { $_.Trim() } | Where-Object { $_ })
        if ($statuses.Count -eq 0) {
            throw "docker inspect returned no health status (output='$rawText'). Run: docker inspect $cid"
        }
        if ($statuses[0] -eq 'healthy') {
            $ready = $true
            break
        }
        Start-Sleep -Seconds 1
    }
} finally {
    $PSNativeCommandUseErrorActionPreference = $oldNativePreference
}
if (-not $ready) {
    throw 'Service not healthy within 60s. Run: docker compose logs app'
}
Write-Host "Service is up: http://localhost:$port"
