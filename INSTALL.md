# Monitor 1.1 安装与升级

本文适用于 `Monitor-1.1.0` 发布包（兼容基线 `antigravity-codex-monitor 2.8.6`，MIT）。

## 1. 环境要求

- Python 3.10+（已在 3.13 实测），建议使用独立虚拟环境。
- 可选执行器：Codex CLI / Codex 桌面端（Monitor 会查找内置 CLI）；DeepSeek Harness（`dsh headless` 可用）。
- 可选独立面板运维脚本：Windows 10/11 + PowerShell。
- 重新构建前端或跑前端测试时需要 Node.js；只使用插件或独立面板不需要 Node.js。

## 2. 标准安装（Antigravity 插件）

```bash
# Windows (PowerShell)
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python install.py doctor
.\.venv\Scripts\python install.py install --force
.\.venv\Scripts\python install.py verify

# macOS / Linux
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python install.py doctor
.venv/bin/python install.py install --force
.venv/bin/python install.py verify
```

- 默认安装目标：`~/.gemini/config/plugins/antigravity-codex-monitor`（可用 `--target-dir` 指定）。
- 安装器会在目标目录写入 `mcp_config.json`、hooks 与 sidecar 配置；不会覆盖不认识的插件目录（会拒绝）。
- `install.py verify --panel-only` 可在没有安装执行器时只验证插件与面板；完整 `verify` 会做真实 MCP 握手与执行器检查。
- 安装或升级后，重启 Antigravity 或重新加载 Monitor MCP 插件，让新面板工具生效。

### DeepSeek Harness（DSH）凭据说明

- 若本机系统环境已配置 `dsh headless`，无需额外步骤。
- 若只在本机 DSH 桌面端保存过凭据：在插件目录的 `mcp_config.json` 启动 `server.py` 的服务 `env` 中加入：
  ```json
  "ANTIGRAVITY_MONITOR_DSH_STORED_AUTH": "1"
  ```
  保存后重启 Monitor MCP；凭据由 DSH 自己的凭据服务读取。
- 便携版或非默认 DSH 路径可用 `ANTIGRAVITY_MONITOR_DSH_PATH` 指定 `dsh` 可执行文件；用 `install.py doctor` 查看探测结果。

## 3. 启动独立面板（可选）

不需要 Antigravity 面板时，可直接运行浏览器面板：

```powershell
# 在项目根目录（已创建 .venv 并安装依赖）
.\.venv\Scripts\python -B plugin\dashboard_server.py --port 18423
```

打开 <http://127.0.0.1:18423/>。

或者使用 Windows 运维脚本（`.venv` 位于项目根目录）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\ops\start-monitor.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\ops\status-monitor.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\ops\stop-monitor.ps1
```

- 独立 dashboard 是 18423 的唯一常驻监听者；嵌入模式 `server.py --enable-http` 使用独占绑定，端口被占时会自动放弃，不会双绑。
- 登录自启：把 `ops\launch-monitor-hidden.vbs` 的快捷方式放到 `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\`（VBS 按自身位置定位 `ops\start-monitor.ps1`）。
- `ops\stop-monitor.ps1` 先调用 `POST /api/shutdown` 优雅关闭；超时才强制结束。
- 健康检查：`GET /healthz`、`GET /readyz`、`GET /api/metrics`、`GET /api/account-switch`。

## 4. 一键部署与回滚（Windows）

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\ops\deploy-monitor.ps1 -Port 18423
```

流程：备份源码/插件/已安装插件到 `runtime\backups\deploy-<时间戳>`（保留最近 3 份）→ `build_ui.py` → Python AST / Node / PowerShell 语法检查 → Python/Node 测试 → `install.py install --force` → 停止/启动服务 → `install.py verify` → UI 冒烟。任一步失败会回滚源码、插件与已安装插件并重启旧版本。

- 只构建或跳过测试：`-NoRestart` / `-SkipTests`。
- 注意：部署脚本回滚的是程序文件，不会回滚 SQLite 数据结构迁移；升级前请备份 `%USERPROFILE%\.codex\antigravity-monitor.sqlite`（以及同目录 `-wal`/`-shm` 文件）。
- 只有做 Windows 运维/启用 `ops/` 脚本时才需要 `.venv` 位于项目根目录。

## 5. 与 CodexPanel 1.2 半自动联动（可选）

1. 单独安装并运行 CodexPanel 1.2（独立项目/软件，不在本仓库包内）。
2. Monitor 默认会读取 `%LOCALAPPDATA%\CodexPanel\panel\meta.json`、`switch_log.json`、`settings.json` 以及 `~/.codex/auth.json` 中的 `account_id`/`email`（只读；不会读取或保存 Token，不会写 `auth.json`）。
3. 5h 剩余额度 ≤6% 时 Monitor 显示「计划切号」并暂停 Codex 自动重试；你在 CodexPanel 点普通「切换」（优化版会自动关闭运行中的 Codex 客户端，切完不启动 Codex）。
4. Monitor 检测到 `auth.json` / `switch_log.json` 变化后自动刷新额度、恢复自动重试并提示。
5. 可用环境变量调整：`ANTIGRAVITY_MONITOR_SWITCH_THRESHOLD`（默认 6）、`ANTIGRAVITY_MONITOR_SWITCH_RELEASE`（默认 10）、`CODEXPANEL_DATA_DIR`（默认 `%LOCALAPPDATA%\CodexPanel`）。

**切号前请尽量等 Monitor 没有执行中的 Codex 任务**；CodexPanel 的关闭流程会打断正在运行的 Codex 任务，半自动联动只负责切号后的刷新与恢复。

## 6. 升级、卸载与数据位置

- 升级：解压新发布包 → 重新运行 `install.py install --force` → 重启 Antigravity / Monitor MCP；账本 schema 会自动向前迁移。
- 卸载插件：`python install.py uninstall`（会移除插件安装目录与相关登记；具体参数见 `python install.py --help`）。
- 本机运行数据（不会随发布包分发）：
  - Monitor 账本：`%USERPROFILE%\.codex\antigravity-monitor.sqlite`
  - Monitor 账号切换联动状态：`%USERPROFILE%\.codex\monitor-account-switch.json`
  - Monitor 指纹数据：`%USERPROFILE%\.codex\monitor-model-fingerprints.json`（可选参考库 `monitor-model-fingerprint-references.json`）
  - Windows 运维日志/备份/截图：项目 `runtime\logs`、`runtime\backups` 等（发布包不含这些目录）
  - CodexPanel 数据：`%LOCALAPPDATA%\CodexPanel\`（由 CodexPanel 自己管理）

## 7. 常见安装问题

- **端口 18423 被占用**：先确认是否已有独立 dashboard 在运行（`ops\status-monitor.ps1`）；若占用者是旧的嵌入式 HTTP 监听，`ops\start-monitor.ps1` 会请求其释放后再接管；无关进程会拒绝操作。
- **安装后新按钮/工具不出现**：重启 Antigravity/DSH 或重新加载 Monitor MCP（旧进程不会自动拥有新面板工具）。
- **`install.py verify` 失败**：检查 Python 依赖、Codex/DSH 执行器是否可用；只想验证面板可加 `--panel-only`。
- **Windows PowerShell 禁止运行脚本**：使用 `powershell -NoProfile -ExecutionPolicy Bypass -File ...`；或仅在当前用户范围调整执行策略。
- **CodexPanel 未安装**：不影响 Monitor 使用；额度阈值提示仍可基于 Monitor 自身额度工作，但没有账号切换检测/刷新联动。

更多问题见 [FAQ.md](docs/FAQ.md)。
