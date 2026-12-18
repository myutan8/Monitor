param(
    [int]$Port = 18423,
    [int]$GracefulSeconds = 6
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'monitor-common.ps1')
$paths = Get-MonitorPaths -Port $Port
$owner = Get-MonitorOwner -Port $Port
if (-not $owner) {
    if (Test-Path -LiteralPath $paths.PidFile) {
        Remove-Item -LiteralPath $paths.PidFile -Force -ErrorAction SilentlyContinue
    }
    "Monitor dashboard is not listening on port $Port."
    exit 0
}

$ownerPid = $owner.Listener.OwningProcess
$graceful = $false
try {
    $headers = @{
        'X-Monitor-Action' = 'shutdown'
        'Origin'           = "http://127.0.0.1:$Port"
    }
    $resp = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/shutdown" -Method Post -Headers $headers `
        -ContentType 'application/json' -Body '{}' -TimeoutSec 5
    if ($resp -and $resp.shutting_down) { $graceful = $true }
} catch {
    $graceful = $false
}

if ($graceful) {
    $deadline = (Get-Date).AddSeconds($GracefulSeconds)
    while ((Get-MonitorListener -Port $Port) -and (Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 200
    }
}

if (Get-MonitorListener -Port $Port) {
    # Fallback for a hung server or an older build without /api/shutdown.
    $current = Get-MonitorOwner -Port $Port
    if ($current) { $ownerPid = $current.Listener.OwningProcess }
    if ($current -and $current.Kind -eq 'embedded') {
        throw "Embedded Monitor HTTP listener (PID $ownerPid) did not release port $Port; refusing to kill the MCP process."
    }
    Stop-Process -Id $ownerPid -Force
    Start-Sleep -Milliseconds 500
    if (Get-MonitorListener -Port $Port) {
        throw "Port $Port is still listening after stopping PID $ownerPid."
    }
    $mode = if ($graceful) { 'forced after graceful timeout' } else { 'forced' }
} else {
    $mode = if ($owner.Kind -eq 'embedded') { 'gracefully (embedded HTTP listener released; MCP process kept)' } else { 'gracefully' }
}

if (Test-Path -LiteralPath $paths.PidFile) {
    Remove-Item -LiteralPath $paths.PidFile -Force -ErrorAction SilentlyContinue
}
"Stopped Monitor dashboard ($mode, PID $ownerPid)."
