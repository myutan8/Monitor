param(
    [int]$Port = 18423,
    [int]$TimeoutSeconds = 30
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'monitor-common.ps1')
$paths = Get-MonitorPaths -Port $Port
$server = $paths.InstalledServer
$existing = Get-MonitorOwner -Port $Port

if ($existing -and $existing.Kind -eq 'embedded') {
    # A Codex-hosted MCP process can act as an HTTP fallback when the dashboard
    # was not running. Ask it to release the HTTP listener (its MCP process
    # stays alive), then let the standalone dashboard take over the port.
    try {
        $headers = @{ 'X-Monitor-Action' = 'shutdown'; 'Origin' = "http://127.0.0.1:$Port" }
        Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/shutdown" -Method Post -Headers $headers `
            -ContentType 'application/json' -Body '{}' -TimeoutSec 5 | Out-Null
    } catch { }
    $takeoverDeadline = (Get-Date).AddSeconds(8)
    while ((Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) -and (Get-Date) -lt $takeoverDeadline) {
        Start-Sleep -Milliseconds 200
    }
    if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
        throw "Embedded Monitor HTTP listener is still holding port $Port; cannot take over."
    }
    $existing = $null
}

function Test-ProcessDescendant {
    param([int]$ChildPid, [int]$AncestorPid)
    $current = Get-CimInstance Win32_Process -Filter "ProcessId = $ChildPid" -ErrorAction SilentlyContinue
    for ($depth = 0; $current -and $depth -lt 6; $depth++) {
        if ([int]$current.ProcessId -eq $AncestorPid) { return $true }
        if (-not $current.ParentProcessId -or [int]$current.ParentProcessId -eq [int]$current.ProcessId) { break }
        $current = Get-CimInstance Win32_Process -Filter "ProcessId = $($current.ParentProcessId)" -ErrorAction SilentlyContinue
    }
    return $false
}

if (-not $existing) {
    foreach ($required in @($paths.Python, $server)) {
        if (-not (Test-Path -LiteralPath $required -PathType Leaf)) {
            throw "Required file not found: $required"
        }
    }
    New-Item -ItemType Directory -Path $paths.RuntimeDir, $paths.LogDir -Force | Out-Null
    Set-MonitorEnvironment
    # Timestamped size/date rotation: keep up to 5 previous logs per stream.
    Rotate-MonitorLogs -Paths $paths -Keep 5
    $process = Start-Process -FilePath $paths.Python `
        -ArgumentList @('-B', ('"' + $server + '"'), '--port', "$Port") `
        -WorkingDirectory $paths.PluginRoot `
        -WindowStyle Hidden `
        -RedirectStandardOutput $paths.StdoutLog `
        -RedirectStandardError $paths.StderrLog `
        -PassThru
    $startedPid = $process.Id
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do {
        Start-Sleep -Milliseconds 300
        try { $owner = Get-MonitorOwner -Port $Port } catch { $owner = $null; throw }
        if ($owner) { break }
        if ($process.HasExited) {
            # The venv redirector may exit while its child owns the port.
            try { $owner = Get-MonitorOwner -Port $Port } catch { $owner = $null }
            if ($owner) { break }
            throw "Monitor dashboard exited during startup with code $($process.ExitCode). Check $($paths.StderrLog)"
        }
    } while ((Get-Date) -lt $deadline)
    if (-not $owner) {
        if ($process -and -not $process.HasExited) { Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue }
        throw "Monitor dashboard did not start listening on 127.0.0.1:$Port within $TimeoutSeconds seconds."
    }
    $existing = $owner
    if (Test-ProcessDescendant -ChildPid $owner.Listener.OwningProcess -AncestorPid $startedPid) {
        Set-Content -LiteralPath $paths.PidFile -Value $owner.Listener.OwningProcess -Encoding ascii
    }
}

$url = "http://127.0.0.1:$Port/"
try {
    $response = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 15
    "Monitor dashboard: $url"
    "Listener PID: $($existing.Listener.OwningProcess)"
    "HTTP: $($response.StatusCode), HTML bytes: $($response.RawContentLength)"
}
catch {
    "Listener PID: $($existing.Listener.OwningProcess)"
    Write-Warning "Port is listening, but HTTP check failed: $($_.Exception.Message)"
    exit 1
}
