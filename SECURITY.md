# Security Policy

## Local-only design

- Monitor's standalone dashboard binds `127.0.0.1` by default and rejects cross-origin state-changing requests (Origin check, custom `X-Monitor-Action` header for write endpoints).
- The release package contains **no credentials, accounts, ledgers, logs, screenshots of real data, or machine-specific paths**.
- Runtime data lives on your machine under `~/.codex/` (ledger, account-switch state, fingerprint data), the installed plugin directory, and the project's local `runtime/` directory (ops scripts only). None of it is uploaded by this project.

## Credentials

- Monitor does not bundle or transmit Codex/DSH credentials. Codex/DSH authentication stays in the official clients' stores.
- CodexPanel integration in Monitor is **read-only**: it reads CodexPanel's local `meta.json`, `switch_log.json`, `settings.json`, and only `tokens.account_id` plus top-level `email`/`plan` from `~/.codex/auth.json`. It never reads/logs access tokens, refresh tokens, API keys, or 2FA secrets, and never writes `auth.json`.
- Sample files under `examples/` are synthetic placeholders and must never contain real credentials.

## Execution permissions

- Default write jobs run in `workspace-write` sandbox with native approval on escalation (`on-request` for Codex, `ask` for DSH).
- `full-access` is explicit opt-in; it bypasses approvals and sandboxing. Only use it in trusted workspaces.
- Approval-policy auto-approval is conservative for auto-readonly; unknown options are not auto-approved.

## Reporting

If you find a security issue in this project, please report it privately to the repository maintainer (do not open a public issue with exploit details). For issues in the upstream project, use its own reporting channel.

## Dependencies

- Runtime Python dependencies are declared in `requirements.txt` (`mcp`, `backports.zstd` for older Python); install them in a virtual environment.
- The release package does not ship a virtual environment or third-party binaries beyond compiled CodexPanel/Python-generated assets in their own projects.
