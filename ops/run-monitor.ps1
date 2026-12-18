param(
    [int]$Port = 18423
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'monitor-common.ps1')
$paths = Get-MonitorPaths -Port $Port
$server = $paths.InstalledServer
foreach ($required in @($paths.Python, $server)) {
    if (-not (Test-Path -LiteralPath $required -PathType Leaf)) {
        throw "Required file not found: $required"
    }
}
New-Item -ItemType Directory -Path $paths.RuntimeDir, $paths.LogDir -Force | Out-Null
Set-MonitorEnvironment
Rotate-MonitorLogs -Paths $paths -Keep 5
$existing = Get-MonitorOwner -Port $Port
if ($existing) {
    Write-Output "Monitor dashboard already listening on 127.0.0.1:$Port (PID $($existing.Listener.OwningProcess)); no duplicate started."
    exit 0
}

$process = Start-Process -FilePath $paths.Python `
    -ArgumentList @('-B', ('"' + $server + '"'), '--port', "$Port") `
    -WorkingDirectory $paths.PluginRoot `
    -WindowStyle Hidden `
    -RedirectStandardOutput $paths.StdoutLog `
    -RedirectStandardError $paths.StderrLog `
    -PassThru
Set-Content -LiteralPath $paths.PidFile -Value $process.Id -Encoding ascii

try {
    Wait-Process -Id $process.Id
    exit $process.ExitCode
}
finally {
    if (Test-Path -LiteralPath $paths.PidFile) {
        $recorded = (Get-Content -LiteralPath $paths.PidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
        if ($recorded -eq "$($process.Id)") {
            Remove-Item -LiteralPath $paths.PidFile -Force -ErrorAction SilentlyContinue
        }
    }
}
