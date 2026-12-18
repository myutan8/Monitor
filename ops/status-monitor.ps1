param(
    [int]$Port = 18423
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'monitor-common.ps1')
$paths = Get-MonitorPaths -Port $Port
Set-MonitorEnvironment
$url = "http://127.0.0.1:$Port/"
$owner = Get-MonitorOwner -Port $Port
if (-not $owner) {
    "STATUS: stopped (nothing listening on 127.0.0.1:$Port)"
    exit 1
}
$listener = $owner.Listener
$pidInfo = $owner.Process
$response = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 15
$state = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/state" -TimeoutSec 60
$executors = $null
try {
    $executorProbe = Join-Path $paths.PluginRoot 'executables.py'
    $probeOutput = & $paths.Python -B $executorProbe 2>$null
    if ($LASTEXITCODE -eq 0) {
        $executors = ($probeOutput -join "`n") | ConvertFrom-Json
    }
}
catch {
    $executors = $null
}

[pscustomobject]@{
    Status = 'running'
    Url = $url
    Pid = $listener.OwningProcess
    Process = $pidInfo.Name
    HttpStatus = $response.StatusCode
    HtmlBytes = $response.RawContentLength
    StateSessions = @($state.sessions).Count
    Ledger = Join-Path $env:CODEX_HOME 'antigravity-monitor.sqlite'
    Language = if ($state.language) { $state.language } else { 'unknown' }
    CodexAvailable = if ($executors) { [bool]$executors.codex.available } else { $null }
    CodexVersion = if ($executors) { $executors.codex.version } else { $null }
    DshAvailable = if ($executors) { [bool]$executors.dsh.available } else { $null }
    DshVersion = if ($executors) { $executors.dsh.version } else { $null }
} | Format-List
