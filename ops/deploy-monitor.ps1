param(
    [int]$Port = 18423,
    [switch]$SkipTests,
    [switch]$NoRestart,
    [int]$TimeoutSeconds = 30
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'monitor-common.ps1')
$paths = Get-MonitorPaths -Port $Port
Set-MonitorEnvironment
$installScript = Join-Path $paths.SourceRoot 'install.py'

$runtimeBackups = Join-Path $paths.RuntimeDir 'backups'
New-Item -ItemType Directory -Path $runtimeBackups -Force | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backup = Join-Path $runtimeBackups "deploy-$stamp"
New-Item -ItemType Directory -Path $backup -Force | Out-Null

function Copy-Tree {
    param([string]$Source, [string]$Destination, [string]$Label)
    if (-not (Test-Path -LiteralPath $Source)) { return }
    New-Item -ItemType Directory -Path $Destination -Force | Out-Null
    robocopy $Source $Destination /E /XD __pycache__ .venv /XF *.pyc *.pyo /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -gt 7) { throw "$Label failed: $Source (robocopy exit $LASTEXITCODE)" }
    $global:LASTEXITCODE = 0
}

Write-Host "==> Backup to $backup"
Copy-Tree -Source (Join-Path $paths.SourceRoot 'plugin') -Destination (Join-Path $backup 'source\plugin') -Label 'Source plugin backup'
Copy-Tree -Source $PSScriptRoot -Destination (Join-Path $backup 'ops') -Label 'Ops backup'
Copy-Tree -Source $paths.PluginRoot -Destination (Join-Path $backup 'installed') -Label 'Installed plugin backup'
Get-ChildItem -LiteralPath $runtimeBackups -Directory -Filter 'deploy-*' -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending | Select-Object -Skip 3 |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

$node = Get-Command node -ErrorAction SilentlyContinue
if (-not $node) { $node = $null }

try {
    Push-Location $paths.SourceRoot
    try {
        Write-Host '==> Build UI'
        $buildScript = Join-Path $paths.SourceRoot 'plugin\ui\build_ui.py'
        if (Test-Path -LiteralPath $buildScript) {
            & $paths.Python -B $buildScript
            if ($LASTEXITCODE -ne 0) { throw 'build_ui.py failed' }
        }

        Write-Host '==> Syntax checks'
        $astCheck = "import ast,pathlib; fs=[p for p in pathlib.Path('plugin').rglob('*.py') if '__pycache__' not in p.parts]; [ast.parse(p.read_text(encoding='utf-8'), filename=str(p)) for p in fs]; print('AST OK', len(fs))"
        & $paths.Python -B -c $astCheck
        if ($LASTEXITCODE -ne 0) { throw 'Python AST check failed' }
        if ($node) {
            Get-ChildItem (Join-Path $paths.SourceRoot 'plugin\scripts\monitor-view') -File |
                Where-Object { $_.Extension -in '.js', '.mjs' } | ForEach-Object {
                    & $node.Source --check $_.FullName
                    if ($LASTEXITCODE -ne 0) { throw "Node syntax check failed: $($_.Name)" }
                }
        }
        foreach ($file in Get-ChildItem $PSScriptRoot -Filter '*.ps1' -File) {
            $tokens = $null; $errors = $null
            [System.Management.Automation.Language.Parser]::ParseFile($file.FullName, [ref]$tokens, [ref]$errors) | Out-Null
            if ($errors.Count -gt 0) { throw "PowerShell syntax error in $($file.Name)" }
        }

        if (-not $SkipTests) {
            Write-Host '==> Python unit tests'
            & $paths.Python -B -m unittest discover -s .\tests -p 'test_*.py'
            if ($LASTEXITCODE -ne 0) { throw 'Python unit tests failed' }
            if ($node) {
                Write-Host '==> Node unit tests'
                & $node.Source --test tests\test_bridge_protocol.mjs tests\test_sync_project.mjs
                if ($LASTEXITCODE -ne 0) { throw 'Node unit tests failed' }
            }
        }

        Write-Host '==> Install plugin'
        & $paths.Python -B $installScript install --force
        if ($LASTEXITCODE -ne 0) { throw 'install.py install failed' }
    } finally {
        Pop-Location
    }

    if (-not $NoRestart) {
        Write-Host '==> Restart dashboard'
        & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'stop-monitor.ps1') -Port $Port
        if ($LASTEXITCODE -ne 0) { throw 'stop-monitor.ps1 failed' }
        & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'start-monitor.ps1') -Port $Port -TimeoutSeconds $TimeoutSeconds
        if ($LASTEXITCODE -ne 0) { throw 'start-monitor.ps1 failed' }
    }

    Write-Host '==> Verify installed plugin'
    $verifyOutput = & $paths.Python -B $installScript verify --python $paths.Python --json
    if ($LASTEXITCODE -ne 0) { throw "install.py verify failed: $verifyOutput" }
    $verify = ($verifyOutput | Select-Object -Last 1) | ConvertFrom-Json
    if (-not $verify.verified -or -not $verify.panel_verified) { throw 'verify did not report verified/panel_verified' }
    Write-Host ("Verified: html_bytes={0} tools={1}" -f $verify.html_bytes, @($verify.tools).Count)

    if (-not $SkipTests -and -not $NoRestart -and $node) {
        Write-Host '==> UI smoke test'
        Push-Location $paths.SourceRoot
        try {
            & $node.Source tests\ui_smoke.mjs "http://127.0.0.1:$Port/"
            if ($LASTEXITCODE -ne 0) { throw 'UI smoke test failed' }
        } finally {
            Pop-Location
        }
    }
    Write-Host "Deploy OK. Backup: $backup"
    exit 0
} catch {
    $failure = $_.Exception.Message
    Write-Warning "Deploy failed: $failure"
    Write-Host '==> Rolling back'
    try {
        if (-not $NoRestart) {
            & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'stop-monitor.ps1') -Port $Port | Out-Null
        }
        if (Test-Path -LiteralPath (Join-Path $backup 'installed')) {
            robocopy (Join-Path $backup 'installed') $paths.PluginRoot /E /XD __pycache__ /XF *.pyc *.pyo /NFL /NDL /NJH /NJS /NP | Out-Null
        }
        if (Test-Path -LiteralPath (Join-Path $backup 'source\plugin')) {
            robocopy (Join-Path $backup 'source\plugin') (Join-Path $paths.SourceRoot 'plugin') /E /XD __pycache__ /XF *.pyc *.pyo /NFL /NDL /NJH /NJS /NP | Out-Null
        }
        if (Test-Path -LiteralPath (Join-Path $backup 'ops')) {
            robocopy (Join-Path $backup 'ops') $PSScriptRoot /E /XD __pycache__ /NFL /NDL /NJH /NJS /NP | Out-Null
        }
        $global:LASTEXITCODE = 0
        if (-not $NoRestart) {
            & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'start-monitor.ps1') -Port $Port -TimeoutSeconds $TimeoutSeconds
        }
        Write-Host "Rollback complete. Backup retained at $backup"
    } catch {
        Write-Warning "Rollback encountered an error: $($_.Exception.Message). Backup: $backup"
    }
    exit 1
}
