# Reconnect to the loopback-only preview. No credentials are saved.
$ErrorActionPreference = 'Stop'
$hostsFile = Join-Path $PSScriptRoot 'runtime/server-4t4/known_hosts'
if (-not (Test-Path -LiteralPath $hostsFile -PathType Leaf)) {
    throw 'Pinned SSH host key file missing.'
}
$uri = 'http://127.0.0.1:8775/'
try {
    $health = Invoke-RestMethod -Uri ($uri + 'api/health') -TimeoutSec 3
} catch {
    $health = $null
}
if ($health) {
    if ($health.avatar_id -ne 'peizong' -or $health.model -ne 'doubao-seeduplex-3.0') {
        throw 'Port 8775 is already used by another service.'
    }
    Write-Host "Peizong preview ready at $uri"
    return
}
Write-Host "After SSH authentication, open $uri and keep this terminal open. Ctrl+C closes only the tunnel."
& ssh.exe -N -T -L '127.0.0.1:8775:127.0.0.1:8775' -o ExitOnForwardFailure=yes -o ServerAliveInterval=25 -o StrictHostKeyChecking=yes -o HostKeyAlias=192.0.2.94 -o "UserKnownHostsFile=$hostsFile" -o UpdateHostKeys=no -p 6025 operator@192.0.2.94
if ($LASTEXITCODE) { throw 'SSH tunnel was not established or has disconnected.' }
