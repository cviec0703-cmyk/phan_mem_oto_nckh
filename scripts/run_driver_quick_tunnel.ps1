$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { throw "Project interpreter not found: $python" }

$cloudflaredDir = Join-Path $env:LOCALAPPDATA 'Programs\cloudflared'
$cloudflared = Join-Path $cloudflaredDir 'cloudflared.exe'
if (-not (Test-Path $cloudflared)) {
    New-Item -ItemType Directory -Path $cloudflaredDir -Force | Out-Null
    $release = Invoke-RestMethod -Uri 'https://api.github.com/repos/cloudflare/cloudflared/releases/latest'
    $asset = $release.assets | Where-Object { $_.name -eq 'cloudflared-windows-amd64.exe' } | Select-Object -First 1
    if (-not $asset -or -not $asset.digest -or $asset.digest -notmatch '^sha256:([a-fA-F0-9]{64})$') {
        throw 'Could not verify the official cloudflared release checksum.'
    }
    $expectedHash = [regex]::Match($asset.digest, '^sha256:([a-fA-F0-9]{64})$').Groups[1].Value.ToLowerInvariant()
    Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $cloudflared
    $actualHash = (Get-FileHash -Path $cloudflared -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actualHash -ne $expectedHash) {
        Remove-Item -Path $cloudflared -Force
        throw 'cloudflared checksum verification failed.'
    }
}

$env:DJANGO_DEBUG = 'false'
$env:DJANGO_SECRET_KEY = (& $python -c 'from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())').Trim()
$env:DJANGO_ALLOWED_HOSTS = '127.0.0.1,localhost,.trycloudflare.com'
$env:DJANGO_SETTINGS_MODULE = 'vehicle_management.driver_settings'
$env:DJANGO_SECURE_SSL = '1'
$env:ADMIN_PORTAL_URL = ''
$serverPort = 8011
$stdoutLog = Join-Path $env:TEMP "driver-server-$PID.out.log"
$stderrLog = Join-Path $env:TEMP "driver-server-$PID.err.log"
$server = $null

try {
    $server = Start-Process -FilePath $python -ArgumentList @('manage.py', 'runserver', "127.0.0.1:$serverPort", '--insecure', '--noreload') -WorkingDirectory $projectRoot -RedirectStandardOutput $stdoutLog -RedirectStandardError $stderrLog -PassThru
    $ready = $false
    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        if ($server.HasExited) {
            if (Test-Path $stderrLog) { Get-Content $stderrLog }
            throw 'The driver-only Django server exited before starting.'
        }
        $client = [System.Net.Sockets.TcpClient]::new()
        try { $client.Connect('127.0.0.1', $serverPort); $ready = $true; break }
        catch { Start-Sleep -Seconds 1 }
        finally { $client.Dispose() }
    }
    if (-not $ready) { throw 'The local driver server did not start listening.' }
    Write-Output 'Starting a temporary HTTPS Cloudflare URL for the driver-only portal. The URL will appear below; stop this task to close access.'
    & $cloudflared tunnel --no-autoupdate --url "http://127.0.0.1:$serverPort"
    if ($LASTEXITCODE -ne 0) { throw "cloudflared exited with code $LASTEXITCODE." }
}
finally {
    if ($server -and -not $server.HasExited) { Stop-Process -Id $server.Id -Force }
    Remove-Item -Path $stdoutLog, $stderrLog -Force -ErrorAction SilentlyContinue
}
