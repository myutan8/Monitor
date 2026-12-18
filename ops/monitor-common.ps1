function Get-MonitorPaths {
    param([int]$Port = 18423)
    $projectRoot = Split-Path -Parent $PSScriptRoot
    # Support both the working layout (<root>\Monitor\install.py) and the flat
    # GitHub release layout (<root>\install.py).
    $sourceRoot = if (Test-Path -LiteralPath (Join-Path $projectRoot 'Monitor\install.py')) {
        Join-Path $projectRoot 'Monitor'
    } else {
        $projectRoot
    }
    $pluginRoot = Join-Path $env:USERPROFILE '.gemini\config\plugins\antigravity-codex-monitor'
    $pidName = if ($Port -eq 18423) { 'dashboard.pid' } else { "dashboard-$Port.pid" }
    $logStem = if ($Port -eq 18423) { 'dashboard' } else { "dashboard-$Port" }
    [pscustomobject]@{
        ProjectRoot = $projectRoot
        SourceRoot = $sourceRoot
        PluginRoot = $pluginRoot
        Python = Join-Path $sourceRoot '.venv\Scripts\python.exe'
        InstalledServer = Join-Path $pluginRoot 'dashboard_server.py'
        SourceServer = Join-Path $sourceRoot 'plugin\dashboard_server.py'
        RuntimeDir = Join-Path $projectRoot 'runtime'
        LogDir = Join-Path $projectRoot 'runtime\logs'
        PidFile = Join-Path (Join-Path $projectRoot 'runtime') $pidName
        StdoutLog = Join-Path (Join-Path $projectRoot 'runtime\logs') "$logStem.stdout.log"
        StderrLog = Join-Path (Join-Path $projectRoot 'runtime\logs') "$logStem.stderr.log"
    }
}

function Set-MonitorEnvironment {
    # The Monitor ledger lives at %USERPROFILE%\.codex. Never inherit a stale or
    # test CODEX_HOME from the parent shell: a wrong value silently opens an empty DB.
    $env:CODEX_HOME = Join-Path $env:USERPROFILE '.codex'
    Remove-Item Env:ANTIGRAVITY_MONITOR_DB -ErrorAction SilentlyContinue
}

function Get-MonitorListener {
    param([int]$Port)
    return Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
}

function Test-MonitorProcess {
    param($Process, [int]$Port = 18423)
    if (-not $Process) { return $false }
    $cmd = [string]$Process.CommandLine
    if (-not $cmd) { return $false }
    $lower = $cmd.ToLowerInvariant()
    $paths = Get-MonitorPaths -Port $Port
    $installed = $paths.InstalledServer.ToLowerInvariant()
    $source = $paths.SourceServer.ToLowerInvariant()
    $isOurServer = $lower.Contains($installed) -or $lower.Contains($source)
    if (-not $isOurServer) { return $false }
    if ($lower -notmatch 'dashboard_server\.py') { return $false }
    $portMatch = [regex]::Match($cmd, '--port\s+["'']?(\d+)')
    if ($portMatch.Success) { return ([int]$portMatch.Groups[1].Value -eq $Port) }
    return ($Port -eq 18423)
}

function Test-MonitorEmbeddedProcess {
    param($Process)
    if (-not $Process) { return $false }
    $cmd = [string]$Process.CommandLine
    if (-not $cmd) { return $false }
    $lower = $cmd.ToLowerInvariant()
    $paths = Get-MonitorPaths -Port 18423
    $installed = $paths.PluginRoot.ToLowerInvariant()
    $source = $paths.SourceRoot.ToLowerInvariant()
    if (-not ($lower.Contains($installed) -or $lower.Contains($source))) { return $false }
    return ($lower.Contains('server.py') -and $lower.Contains('--enable-http'))
}

function Get-MonitorOwner {
    param([int]$Port = 18423)
    $listeners = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
    if (-not $listeners.Count) { return $null }
    foreach ($listener in $listeners) {
        $process = Get-CimInstance Win32_Process -Filter "ProcessId = $($listener.OwningProcess)" -ErrorAction SilentlyContinue
        if (Test-MonitorProcess -Process $process -Port $Port) {
            return [pscustomobject]@{ Kind = 'dashboard'; Listener = $listener; Process = $process }
        }
    }
    foreach ($listener in $listeners) {
        $process = Get-CimInstance Win32_Process -Filter "ProcessId = $($listener.OwningProcess)" -ErrorAction SilentlyContinue
        if (Test-MonitorEmbeddedProcess -Process $process) {
            return [pscustomobject]@{ Kind = 'embedded'; Listener = $listener; Process = $process }
        }
    }
    throw "Port $Port is occupied by an unrelated process (PID $($listeners[0].OwningProcess)); refusing to touch it."
}

function Rotate-MonitorLogs {
    param($Paths, [int]$Keep = 5)
    foreach ($base in @($Paths.StdoutLog, $Paths.StderrLog)) {
        if (-not (Test-Path -LiteralPath $base)) { continue }
        $item = Get-Item -LiteralPath $base -ErrorAction SilentlyContinue
        if (-not $item) { continue }
        if ($item.Length -gt 0) {
            $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
            $dest = "$base.$stamp"
            try {
                Move-Item -LiteralPath $base -Destination $dest -Force -ErrorAction Stop
                $pattern = (Split-Path -Leaf $base) + '.*'
                Get-ChildItem -LiteralPath $item.DirectoryName -Filter $pattern -File -ErrorAction SilentlyContinue |
                    Where-Object { $_.Name -match '\.\d{8}-\d{6}$' } |
                    Sort-Object LastWriteTime -Descending |
                    Select-Object -Skip $Keep |
                    Remove-Item -Force -ErrorAction SilentlyContinue
                "Rotated log: $dest"
            } catch {
                Write-Warning "Could not rotate log ${base}: $($_.Exception.Message)"
            }
        }
    }
}
