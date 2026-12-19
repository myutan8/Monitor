<div align="center">

# Monitor 1.1

**让 Antigravity 直接调用与协同调度 Codex 及 DeepSeek Harness (DSH) 的 MCP 插件与本地任务面板**

*双执行器切换 · 对话级派单开关 · 租约心跳 · 权限审批 · 自动重试 · CodexPanel 半自动切号联动*

项目版本：**1.1.0** · 兼容基线：`antigravity-codex-monitor 2.8.6` · License: MIT

</div>

> 本项目是基于开源项目 [antigravity-codex-monitor](https://github.com/Lyl101010/antigravity-codex-monitor)（作者 Lyl101010，v2.8.6）的本地增强分支，**GitHub 发布版本为 Monitor 1.1.0**。
> 本项目兼容基线为 `antigravity-codex-monitor 2.8.6`；当前版本为 **1.1.0**（`VERSION`、`plugin/plugin.json`、界面与文档同步）。插件在 Antigravity 中的显示名称已改为 **Monitor**，并使用自绘的 Monitor 图标（`plugin/assets/logo.svg`，与 Monitor 界面左上角图标一致）。
>
> **本仓库与发布包不包含任何本地数据**：没有真实账号、Token、账本、会话历史、日志、备份或真实截图。文档中的截图均使用合成示例数据；示例账号/目录/令牌均为占位演示内容。

## 这是什么：在 Antigravity 中调用 Codex 与 DSH

**Monitor** 是面向 **Antigravity** 的本地 MCP 插件与任务监控面板（内置嵌入式面板，并支持本机独立浏览器面板 `127.0.0.1:18423`）。安装插件后，你可以在 **Antigravity** 对话中直接调用本机的 **Codex**（Codex CLI / 桌面端）和 **DeepSeek Harness (DSH)** 执行任务：

- **Antigravity 调度双执行器**：通过 MCP 工具在 Antigravity 中把编码、重构、测试、审查等任务派发给 **Codex** 或 **DSH**，在面板顶部随时切换下一次派单使用的执行器、模型、推理档位与工作区隔离模式（Worktree / Auto / In-place）。
- **对话级派单开关（默认关闭）**：新对话默认锁定派单；需在当前对话的 Monitor 面板点击 `开启派单` 并明确要求派单后，Antigravity 才会调用 Codex / DSH，避免日常对话被意外外派。
- **过程可视化与自动回传**：实时查看命令执行、文件变更、问答卡片与权限审批，支持运行中插队纠偏（steer）或中止；任务完成或需要决策时，通过事件 sidecar 自动通知并回传给原 Antigravity 对话。

## 界面预览

![Monitor 1.1 主界面](docs/images/monitor-1.0-overview.png)

*合成示例：Codex 任务、折叠过程、最终回复与工作区权限菜单*

![计划切号半自动联动](docs/images/monitor-1.0-switch-plan.png)

*合成示例：5h 额度仅剩 5% 时进入「计划切号」并暂停 Codex 自动重试*

## Monitor 1.1 主要优化

### 1. 界面与交互

- 白色极简 UI，支持 Antigravity 窄侧栏与独立浏览器面板，320 / 480 / 680 / 900 / 1280 宽度自适应。
- **增量渲染**：消息按轮次 keyed 增量更新，轮询只替换变化的轮次；填写问题/回复时保持焦点与选区；新内容在非底部时显示「有新消息 ↓」。
- **执行块懒渲染**：默认折叠的 Codex/DSH 执行过程不预生成 `.exec-body` DOM；单轮默认只渲染最近 120 条事件，可展开更早事件或向服务器加载历史页。
- Markdown / 代码高亮按内容 hash 缓存；回复卡片去重边框，改为接近纯文本的阅读样式。
- 弹窗支持焦点陷阱、关闭后恢复焦点、ARIA 标注、460px 以下单列布局；测满载、永久删除增加二次确认。
- 模型菜单、档位、底部模型标签按下一次派单路由显示：切 DSH 显示 DSH 模型，切 Codex 显示 Codex 模型；Codex 目录默认只展示 GPT-6 及以上版本（隐藏 GPT-5.x）。
- 工具箱四个标签页：诊断 / 桌面队列 / 重试·死信 / 审批策略。

### 2. 执行权限与审批

- 输入框底部新增 **执行权限菜单**：
  - **仅可查看**（`read-only`）：只读沙箱，不允许修改文件；
  - **工作区内修改**（`workspace-write`，**默认**）：可在任务自己的工作区/工作树内读写修改，不需要审批；越出工作区、联网或申请更高权限时走原生审批；
  - **完全权限**（`full-access`）：不受沙箱限制，执行器不再弹审批，需用户显式选择；chip 会显示琥珀色警示。
- 权限按对话保存，并在每个任务启动时冻结快照；升级时仍在运行的写任务保持原有权限，不会中途变化。
- Codex：`workspace-write` + `approvalPolicy="on-request"`（只读任务 `read-only` + `on-request`）；只有显式「完全权限」使用 `danger-full-access + never`。
- DSH headless：`--permission-mode workspace-write --approval-policy ask`；只有「完全权限」使用 `danger-full-access + never`。
- 审批策略（工具箱 → 审批策略）：
  - `ask_all`（默认）：全部需确认；
  - `auto_readonly`：保守只读白名单命令自动放行，写入/未知命令转人工；
  - `auto_all`：全部自动放行；`deny_all`：全部自动拒绝；
  - 审批超时可设为自动拒绝或继续等待；Codex 与 DSH 审批统一接入策略层，并保留审计记录。
- 只读自动放行采用保守规则，拒绝重定向、管道、分号等 shell 元字符以及 `--output=`、`-fprint*`、`--pre=` 等可能写文件/执行钩子的参数；无法识别的选项标签不会自动猜测，会保留人工确认。

### 3. 线程租约 / 心跳（schema 22）

- 账本新增 `thread_leases` 与 `thread_lease_events` 表：记录线程、占用方、派单、PID、获取时间、心跳时间、过期时间。
- Codex / DSH worker 每 8 秒心跳一次（TTL 30 秒）；会话建立后自动把占位租约迁移到原生线程；结束时释放。
- `/api/state` 下发租约；界面在任务顶部显示占用方、心跳时间、派单/PID、写冲突或疑似僵死状态。
- 运行中的 Monitor 租约不能从面板释放（需先中止任务）；僵死租约可「安全释放」，外部写冲突可「清除冲突提示」。
- 遇到 `already has an active writer` / `already owned by an active write handle` 会记录为外部冲突并在面板说明占用方。

### 4. 自动重试 / 死信（schema 22）

- `jobs` 新增尝试次数、最大尝试数、下次重试时间、错误分类、失败阶段、重试/死信状态等字段。
- 后台调度线程默认每 5 秒 tick：
  - 只对**无写副作用**的失败自动重试：写任务一旦出现命令或文件变更事件立即进入死信，不会重复执行有副作用的操作；
  - 可重试错误：`capacity` / `rate_limit` / `network` / `active_writer` / `resource_conflict`，以及启动前的 `prelaunch/workspace` 失败；
  - 指数退避（默认 30 秒起，翻倍，上限 600 秒）；超过最大次数（默认 3）进入死信；
  - 启动失败累计 3 次后进入死信，防止无限重试。
- 历史失败任务在升级 schema 时直接归入死信，不自动重跑；可在面板手动重试或放弃。
- 界面在失败轮次显示第 N/M 次尝试、失败阶段、错误分类、错误摘要、下次重试倒计时与立即重试/放弃按钮；工具箱「重试·死信」可统一管理。
- 手动重试允许额外一次尝试，并复用 `routing.start_job(..., retry=True)` 的安全续跑逻辑。

### 5. 模型指纹 v2

- 探针从「8 个随机整数 + 8 个随机词 + 合规题」升级为**一行 JSON：300 个 1–9 随机整数**；只统计数字分布，不考推理。
- 前 2 次有效校准建立基线（`established` → `collecting`），第 3 次起与基线比较 JSD：
  - 默认 `< 0.025` 且合规 → `match`；
  - `≥ 0.025` → `drift`；`≥ 0.05` 且合规下降 → `suspect`；输出无效 → `insufficient`；
  - 阈值可用环境变量 `ANTIGRAVITY_MONITOR_FINGERPRINT_DRIFT_JSD` / `ANTIGRAVITY_MONITOR_FINGERPRINT_SUSPECT_JSD` 调整。
- 支持可选参考分布库 `~/.codex/monitor-model-fingerprint-references.json`（或 `ANTIGRAVITY_MONITOR_FINGERPRINT_REFERENCES`），报告最接近的参考模型；没有参考库时只能判断“相对自身基线漂移”，不能直接指认“实际是哪个模型”。
- 旧 v1 小样本基线自动迁移为 `legacy_baseline` / `legacy_fingerprint`；运行期元数据指纹（`model` / `reasoning_effort` / `service_tier` 对账）与行为指纹分开显示。
- 指纹是启发式统计信号，不是密码学身份证明；建议上游稳定时在真实模型上采 3 次以上校准阈值。

### 6. 性能与可观测性

- `/api/state` 在全局快照未截断（会话数 < 25）且非搜索时跳过额外的 scoped 构建；`/api/panel-context` 2.5 秒短缓存并在设置变更时失效；指纹缓存 0.5 秒、有活跃任务时 0.1 秒短 TTL；模型目录前端缓存 60 秒并支持手动刷新。
- `_fit_state` 超预算路径使用增量字节跟踪，减少全量序列化；quota 扫描移入后台线程；日志请求带耗时头。
- 新增 `GET /healthz`、`GET /readyz`、`GET /api/metrics`、`GET /api/account-switch`；响应头 `X-Request-Duration`；慢请求/错误写入 `~/.codex/monitor-http-metrics.jsonl`（5MB 轮转保留 3 份）。
- 慢请求阈值默认 250ms（`ANTIGRAVITY_MONITOR_SLOW_MS`）。
- 优雅退出：`POST /api/shutdown`（同源 + `X-Monitor-Action: shutdown` 校验）+ SIGINT/SIGTERM/SIGBREAK 信号处理；`ops/stop-monitor.ps1` 先请求优雅退出，超时才强制结束。
- 端口归属：独立 dashboard 是 18423 的唯一常驻监听者；嵌入 `server.py --enable-http` 使用独占绑定，端口被占时自动放弃，不会双绑；`ops/start-monitor.ps1` 在必要时可要求嵌入监听释放 HTTP 线程后再接管。

### 7. 与 CodexPanel 1.2 半自动联动（可选）

- Monitor 只读 CodexPanel 的 `%LOCALAPPDATA%\CodexPanel\panel\meta.json`、`switch_log.json`、`settings.json` 与 `~/.codex/auth.json` 的 `account_id` / `email`（不读取/记录 Token，不写 `auth.json`）。
- 额度合并：如果 CodexPanel 当前账号缓存额度的更新时间比 Monitor 的旧 rollout 额度新，则优先使用 CodexPanel 额度；账号切换后旧 Monitor 额度自动失效。
- **5h 剩余额度 ≤ 6%** → 进入「计划切号」：界面显示琥珀色横幅，暂停 Codex 自动重试（DSH 不受影响，手动重试仍可）。
- 在 CodexPanel 点切号后，Monitor 检测 `auth.json` / `switch_log.json` 变化：清除计划、刷新额度、恢复自动重试并提示「已检测到 Codex 账号切换」；5h 剩余回升到 **> 10%** 也会自动解除计划。
- 触发阈值可通过 `ANTIGRAVITY_MONITOR_SWITCH_THRESHOLD`（默认 6）与 `ANTIGRAVITY_MONITOR_SWITCH_RELEASE`（默认 10）调整；状态保存在 `~/.codex/monitor-account-switch.json`。
- **半自动的含义**：不会自动切号，也不会修改 `auth.json`；你在 CodexPanel 手动点「切换」即可。CodexPanel 1.2 优化版中普通「切换」会先自动关闭运行中的 Codex/ChatGPT 客户端、换 auth、**不启动 Codex**；「切换并登录」才会在切号后启动 Codex 桌面端。
- 局限：切号时如果仍有 Codex 任务在执行，CodexPanel 关闭 Codex 进程会打断该任务；半自动只负责切号后的额度刷新与恢复，不会阻止 CodexPanel 关进程。建议等 Monitor 没有执行中的 Codex 任务或显示「计划切号」后再切。
- 未实现：全自动切号（需要给 CodexPanel 增加本地 CLI 并复用其切号锁/冷却/回滚逻辑，由 Monitor 在排空后调用）。

### 8. 模型菜单修复

- 修复「切到 DSH 后模型菜单仍显示 GPT」：模型菜单、档位、底部模型标签与 `exec-dsh` 布局统一按 `routeExecutor()`（下一次派单路由）显示，不再受当前查看的旧轮次执行器影响。
- Codex 目录前端统一过滤：只保留 GPT 主版本 ≥ 6 的模型（隐藏 GPT-5.6/5.5 等），DSH 目录不受影响。
- 修复模型目录并发加载竞态（in-flight Promise 去重）；上下文晚到时刷新已打开的菜单。

### 9. 对话级派单硬开关（默认关闭）

- 为了彻底避免 Antigravity 自动派单，Monitor 在派单入口加了**按对话的后端硬门禁**：新对话默认 `开启派单`。
- 面板顶部 Codex/DSH 选择器右侧有开关按钮：
  - `▶ 开启派单` → 点击后变成 `● 派单已开启`；仅对当前对话生效，再点一次关闭；状态保存在 `~/.codex/monitor-dispatch-gates.json`，重启不丢。
  - **打开 Monitor 页面本身不算开启**，必须手动点这个开关；模型不能自己开启（设置工具为 app-only，仅面板可见）。
- 关闭状态下后端拒绝：
  - `open_codex_monitor`（新建/打开派单，含模型自动打开面板）；
  - `set_monitor_executor`（切换下一单执行器）；
  - `continue_monitor_dispatch`（续派新轮次）；
  - 该对话的自动重试调度（保留 scheduled，不启动）。
- 关闭状态下仍允许：查看状态/诊断/历史、回答已有任务的问题与审批、插队纠偏（steer）、中止（cancel）、手动重试/放弃旧任务；正在跑的任务不会被杀掉。
- 开启状态下仍需**你明确要求派单**才会派；中途说“你直接做，不要派单”模型会直接做，不会因为开关开着就强制派单；想彻底锁住就再点一下关掉。
- 规则层（`plugin/rules/AGENTS.md`、`plugin/skills/monitor-dispatch/SKILL.md`）也改成严格 opt-in：只有明确要求派单/交给 Codex 或 DSH/使用 Monitor 时才允许派单；普通编码、数据审计、批处理、脚本、审查、图表等不会自动派单。
- 新增 app-only MCP 工具 `set_dispatch_gate`（工具总数 52）和 `POST /api/dispatch-gate`；`/api/panel-context` 返回 `dispatch_enabled`。
- 局限：门禁按 `conversation_id` 生效，Antigravity 正常使用无额外步骤；若从 Codex 等其它宿主直接调用 Monitor MCP，需要为该宿主使用的 conversation_id 在面板中开启（未开启时同样被拒绝）。

## 快速开始

### 环境要求

- Python 3.10+（已在 3.13 实测）；预编译的 `plugin/ui/app.html` 不需要 Node.js（只有运行前端测试/重新构建 UI 才需要 Node.js）。
- 可选执行器：Codex CLI/桌面端；DeepSeek Harness（`dsh headless`）。
- 可选联动：CodexPanel 1.2（独立软件，不在本仓库内）。

### 安装

```bash
# 解压后进入 Monitor-1.1.0 目录
python -m venv .venv
# Windows: .venv\Scripts\python -m pip install -r requirements.txt
# macOS/Linux: .venv/bin/python -m pip install -r requirements.txt

python install.py doctor
python install.py install --force
python install.py verify
```

- `install.py install` 会把插件安装到 `~/.gemini/config/plugins/antigravity-codex-monitor`（可用 `--target-dir` 修改），并生成 `mcp_config.json`、hooks 与 sidecar 配置。
- `install.py verify --panel-only` 可在没有执行器时只验证 MCP 工具与面板；完整 `verify` 会做真实 MCP 握手与执行器检查。
- 安装或升级后，请重启 Antigravity 或重新加载 Monitor MCP 插件（已运行的旧 MCP 进程不会自动获得新增的面板工具）。
- Codex/DSH 的登录凭据由各自客户端管理；Monitor 不会打包或复制任何真实凭据。

### 启动独立面板（可选，Windows）

- 直接运行：`.venv\Scripts\python -B plugin\dashboard_server.py --port 18423`，打开 `http://127.0.0.1:18423/`。
- 使用运维脚本（要求 `.venv` 位于项目根目录）：
  ```powershell
  powershell -NoProfile -ExecutionPolicy Bypass -File .\ops\start-monitor.ps1
  powershell -NoProfile -ExecutionPolicy Bypass -File .\ops\status-monitor.ps1
  powershell -NoProfile -ExecutionPolicy Bypass -File .\ops\stop-monitor.ps1
  ```
- 需要开机自启时，把 `ops\launch-monitor-hidden.vbs` 的快捷方式放入当前用户启动文件夹（VBS 会按自身位置定位 `ops\start-monitor.ps1`）。
- 默认只监听 `127.0.0.1`；不对外网开放。

### 使用 CodexPanel 半自动联动

1. 按 `INSTALL.md` 或 CodexPanel 自身文档安装并启动 CodexPanel 1.2；
2. 在 Monitor 中正常使用；当 5h 剩余 ≤6% 时会出现「计划切号」横幅；
3. 在 CodexPanel 选择下一个账号，点 **切换**（普通切换会自动关闭 Codex 客户端但不会启动 Codex）；
4. Monitor 自动检测账号变化、刷新额度并恢复自动重试，无需额外操作；
5. 切号前尽量等 Monitor 没有执行中的 Codex 任务；更详细流程见 [docs/USAGE.md](docs/USAGE.md)。

## 执行权限与审批：重要说明

| 权限 | 沙箱（Codex / DSH） | 审批行为 |
| --- | --- | --- |
| 仅可查看 | `read-only` | 需要更高权限时走原生审批（`on-request` / `ask`） |
| **工作区内修改（默认）** | `workspace-write` | 工作区内修改直接执行；越出工作区/联网/提权时走原生审批 |
| 完全权限 | `danger-full-access` | 不弹审批（`never`），需显式选择 |

- 审批策略只对执行器发出的**原生 approval 请求**生效；默认 `workspace-write + on-request/ask` 下，普通工作区修改不会弹卡片，只有更高权限操作才会触发。
- `auto_readonly` 的白名单非常保守：只读命令且不含重定向/管道/分号等；无法确认一律转人工。
- 如果选择「完全权限」，审批策略会被绕过（执行器不再请求审批）；请谨慎使用。

## 常用环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `ANTIGRAVITY_MONITOR_WRITE_SANDBOX` | `workspace-write` | 旧版全局默认写沙箱（面板权限菜单优先） |
| `ANTIGRAVITY_MONITOR_SWITCH_THRESHOLD` | `6` | 5h 剩余额度 ≤ 此值进入计划切号 |
| `ANTIGRAVITY_MONITOR_SWITCH_RELEASE` | `10` | 5h 剩余额度 > 此值解除计划 |
| `CODEXPANEL_DATA_DIR` | `%LOCALAPPDATA%\CodexPanel` | CodexPanel 数据目录（只读） |
| `ANTIGRAVITY_MONITOR_FINGERPRINT_DRIFT_JSD` | `0.025` | 行为指纹漂移阈值 |
| `ANTIGRAVITY_MONITOR_FINGERPRINT_SUSPECT_JSD` | `0.05` | 行为指纹疑似阈值 |
| `ANTIGRAVITY_MONITOR_FINGERPRINT_REFERENCES` | `~/.codex/monitor-model-fingerprint-references.json` | 可选参考分布库 |
| `ANTIGRAVITY_MONITOR_FINGERPRINT_TTL` | `0.5` | 状态指纹空闲 TTL（秒）；活跃任务使用 0.1s 短 TTL |
| `ANTIGRAVITY_MONITOR_CONTEXT_TTL` | `2.5` | `/api/panel-context` 短缓存（秒） |
| `ANTIGRAVITY_MONITOR_SLOW_MS` | `250` | 慢请求记录阈值（毫秒） |
| `ANTIGRAVITY_MONITOR_RETRY_BASE_SECONDS` | `30` | 自动重试基础退避（秒） |
| `ANTIGRAVITY_MONITOR_RETRY_TICK_SECONDS` | `5` | 重试调度 tick（秒） |
| `ANTIGRAVITY_MONITOR_DISABLE_RETRY_SCHEDULER` | — | 设为 `1` 禁用后台重试调度（测试/维护用） |

## 项目结构

```text
Monitor-1.1.0/
├─ plugin/                  # 插件源码、预编译 UI、脚本、资源
├─ ops/                     # Windows 启停/状态/部署脚本（路径自适应）
├─ tests/                   # Python unittest + Node 测试 + 浏览器 smoke
├─ examples/                # 合成示例工作区、示例 CodexPanel 状态（非真实数据）
├─ docs/                    # 优化说明、使用指南、FAQ、声明、合成截图
├─ install.py               # 安装/升级/卸载/体检/验收
├─ requirements.txt
├─ install.py / README / INSTALL / CHANGELOG / SECURITY / LICENSE / VERSION
```

更详细的优化说明见 [docs/OPTIMIZATIONS.md](docs/OPTIMIZATIONS.md)，使用步骤见 [docs/USAGE.md](docs/USAGE.md)，常见问题见 [docs/FAQ.md](docs/FAQ.md)，免责声明见 [docs/DISCLAIMER.md](docs/DISCLAIMER.md)。

## 运行测试

```bash
# Python 单元测试（34 项）
python -m unittest discover -s tests -p "test_*.py" -v

# Node 测试（需要 Node.js）
node --test tests/test_bridge_protocol.mjs tests/test_sync_project.mjs

# 浏览器 smoke（需要先启动 panel 服务，默认使用 18424/18423 等隔离端口）
node tests/ui_smoke.mjs http://127.0.0.1:18424/
node tests/embedded_smoke.mjs http://127.0.0.1:18424/
```

> UI/嵌入 smoke 会打开无头 Chrome（`CHROME_PATH` 可指定），使用隔离端口与合成测试数据；不要在真实账号上直接运行修改型测试。

## 致谢与声明

- 基于 [antigravity-codex-monitor](https://github.com/Lyl101010/antigravity-codex-monitor)（Lyl101010，MIT）的架构与早期实现；本分支的优化与新增功能同样以 MIT 许可发布，详见 [docs/DISCLAIMER.md](docs/DISCLAIMER.md) 与 `LICENSE`。
- 本项目为第三方本地工具，与 OpenAI、Anthropic、Google、DeepSeek 等公司无关联；不提供任何账号、额度、规避风控或保证服务可用性的承诺。
- 账号、凭据、任务数据均只保存在你自己的本机；使用本项目产生的一切后果由使用者自行承担。
