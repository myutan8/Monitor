# Monitor 1.0

**Local-first task panel for Codex and DeepSeek Harness (DSH), with enhanced orchestration, permissions, approvals, retries, and half-automatic CodexPanel account-switch awareness.**

Project version: **1.0.0** · Compatibility base: `antigravity-codex-monitor 2.8.6` · MIT License

> This is a locally enhanced branch of the open-source project [antigravity-codex-monitor](https://github.com/Lyl101010/antigravity-codex-monitor) by Lyl101010 (v2.8.6). The GitHub release version is **Monitor 1.0.0**; `plugin/plugin.json` keeps `2.8.6` for upstream update compatibility. The release package contains **no credentials, accounts, ledgers, logs, or real screenshots**; all screenshots and examples are synthetic.

![Monitor 1.0 overview](docs/images/monitor-1.0-overview.png)

## Highlights

- **Modern responsive UI**: white minimal design, incremental keyed rendering with focus preservation, lazy execution blocks, Markdown highlighting cache, modal focus trap, narrow-pane support (320–1280px).
- **Routing-aware model menus**: switching to DSH shows DeepSeek models; Codex catalog shows GPT-6+ (GPT-5.x hidden); in-flight model loading is deduplicated.
- **Execution permission menu**: Read-only / **Workspace-write (default)** / Full-access. Every job freezes its permission snapshot at launch. Codex uses `approvalPolicy=on-request`; DSH uses `--approval-policy ask` unless full-access.
- **Approval policies**: `ask_all` (default), `auto_readonly` (conservative whitelist), `auto_all`, `deny_all`, timeout handling, audit log; unknown options are never guessed.
- **Thread leases**: 8s heartbeats, 30s TTL, conflict detection (`active writer`), stale-lease safe release, lease banner in UI.
- **Automatic retry / dead-letter**: safe no-side-effect failures get exponential backoff; write jobs with commands/file changes go straight to dead-letter; manual retry/abandon UI and retry queue drawer.
- **Model fingerprint v2**: 300 random integers (1–9), 2-run baseline, JSD thresholds 0.025 / 0.05, optional reference-distribution library, legacy v1 migration.
- **Half-automatic CodexPanel 1.2 linkage**: reads CodexPanel's cached quota and switch log (read-only); when 5h remaining ≤6%, enters "plan to switch" (amber banner, pauses Codex auto-retry). After you switch in CodexPanel, Monitor detects `auth.json`/`switch_log.json`, refreshes quota and resumes retries. Release threshold >10%. It never writes `auth.json` and never switches accounts by itself.
- **Performance / observability / ops**: state and panel-context caches, background quota scanner, `/healthz`, `/readyz`, `/api/metrics`, request duration headers, graceful shutdown, port ownership fix (embedded HTTP no longer double-binds 18423), Windows start/stop/status/deploy scripts with rollback.

## Quick Start

```bash
python -m venv .venv
# Windows: .venv\Scripts\python -m pip install -r requirements.txt
# macOS/Linux: .venv/bin/python -m pip install -r requirements.txt
python install.py doctor
python install.py install --force
python install.py verify
```

Restart Antigravity or reload the Monitor MCP after installing. For a standalone browser panel, run `.venv\Scripts\python -B plugin\dashboard_server.py --port 18423` or `ops\start-monitor.ps1` (Windows; `.venv` at project root), then open <http://127.0.0.1:18423/>.

### Half-automatic CodexPanel workflow

1. Keep CodexPanel 1.2 installed separately (not bundled here).
2. When 5h remaining quota is ≤6%, Monitor shows "Plan switch" and pauses Codex automatic retries.
3. In CodexPanel click **Switch** (plain "切换"): the optimized 1.2 build automatically closes running Codex/ChatGPT clients, swaps `auth.json`, and **does not launch Codex**.
4. Monitor automatically detects the switch, refreshes quota from CodexPanel's cache, resumes retries, and shows a confirmation banner.

See [README.md](README.md) (Chinese, primary), [docs/USAGE.md](docs/USAGE.md), [docs/FAQ.md](docs/FAQ.md), [docs/OPTIMIZATIONS.md](docs/OPTIMIZATIONS.md), and [docs/DISCLAIMER.md](docs/DISCLAIMER.md).

## Tests

```bash
python -m unittest discover -s tests -p "test_*.py" -v
node --test tests/test_bridge_protocol.mjs tests/test_sync_project.mjs
# optional browser smoke against a running test server:
node tests/ui_smoke.mjs http://127.0.0.1:18424/
node tests/embedded_smoke.mjs http://127.0.0.1:18424/
```

## Attribution & License

MIT License. Based on `antigravity-codex-monitor` by Lyl101010 (MIT). Not affiliated with OpenAI, Google, DeepSeek, or other vendors. Use at your own risk; see [docs/DISCLAIMER.md](docs/DISCLAIMER.md).


## Low-memory mode (optional)

Set `ANTIGRAVITY_MONITOR_LOW_MEMORY=1` or append `--low-memory` to the Monitor MCP server arguments. A lightweight stdio JSON-RPC transport replaces the full `mcp` SDK import; all 51 tool schemas and the UI resource are byte-for-byte identical to the SDK mode. Measured per MCP process (after initialize + tools/list): working set 77.0 → 45.8 MB, private commit 61.8 → 35.5 MB. Restart the host/MCP to take effect; remove the flag to revert.
