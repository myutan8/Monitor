# Changelog

本项目基于 `antigravity-codex-monitor 2.8.6`（MIT，Lyl101010）做本地增强；`plugin/plugin.json` 兼容版本保持 `2.8.6`，GitHub 发布版本为 **Monitor 1.0.0**。

## [1.0.0] - 发布版

### 新增：界面与交互

- 重做白色极简 UI，支持 320/480/680/900/1280 宽度自适应、Antigravity 窄侧栏与独立浏览器面板。
- 任务分组侧栏、消息分层（折叠执行过程 + 始终显示最终回复）、命令/文件变更/任务列表/diff 高亮与文件预览。
- 增量 keyed 渲染：轮询只更新变化轮次；输入焦点与选区保护；非底部时显示「有新消息 ↓」。
- 折叠执行块懒渲染；单轮默认最近 120 条事件，可本地展开或从服务器加载更早历史；Markdown/高亮按内容 hash 缓存。
- 弹窗焦点陷阱、关闭恢复焦点、ARIA 标注、窄屏单列、测满载与永久删除二次确认。
- 模型菜单/档位/底部标签按「下一次派单路由」显示：切 DSH 显示 DSH 模型，切 Codex 显示 GPT 模型；Codex 目录默认仅显示 GPT-6+（隐藏 GPT-5.x）。
- 工具栏/模型目录并发加载去重；上下文晚到时刷新已打开菜单。
- 工具箱四个标签页：诊断 / 桌面队列 / 重试·死信 / 审批策略。

### 新增：执行权限

- 输入框底部新增执行权限菜单：**仅可查看 / 工作区内修改（默认）/ 完全权限**。
- 权限按对话保存并在任务启动时冻结快照；升级时正在运行的写任务保持原权限。
- 默认写任务改为 `workspace-write`：Codex 使用 `approvalPolicy="on-request"`，DSH 使用 `--permission-mode workspace-write --approval-policy ask`；只有显式「完全权限」使用 `danger-full-access + never`。
- 回退脚本 `run-codex.ps1/.sh` 默认同步改为 `workspace-write`，非 full-access 追加 `approval_policy=on-request`。

### 新增：审批策略（schema 22）

- 按对话配置 `ask_all / auto_readonly / auto_all / deny_all`，超时秒数与 `deny/wait` 策略。
- Codex 与 DSH 原生 approval 请求统一进入策略层；只读白名单采用保守命令判断，拒绝 shell 元字符、`--output=`、`-fprint*`、`--pre=` 等写入/执行参数。
- 无法识别的选项标签不会自动猜测，保留人工确认。
- 审批记录写入 `approval_audit`，可在面板查看。

### 新增：线程租约 / 心跳（schema 22）

- `thread_leases` / `thread_lease_events` 表；worker 8 秒心跳、30 秒 TTL；会话建立后迁移到原生线程；结束释放。
- `/api/state` 下发租约；界面显示占用方、心跳、派单/PID、写冲突或疑似僵死状态；支持安全释放僵死租约、清除外部写冲突提示。
- `already has an active writer` / `already owned by an active write handle` 会记录为外部冲突。

### 新增：自动重试 / 死信（schema 22）

- `jobs` 生命周期字段（尝试次数、最大次数、下次重试、错误分类、失败阶段、重试/死信状态）。
- 后台调度器对无写副作用的安全失败（capacity / rate_limit / network / active_writer / resource_conflict 与启动前失败）做指数退避重试；写任务出现命令/文件事件后立即死信。
- 历史失败任务迁移时直接进入死信，不自动重跑；支持面板手动重试/放弃。
- 失败轮次显示尝试次数、阶段、错误分类、下次重试倒计时。

### 新增：模型指纹 v2

- 采用 300 个 1–9 随机整数的单行 JSON 探针；前 2 次建立本地基线，第 3 次起按 JSD（默认 0.025/0.05 阈值）判定 `match/drift/suspect/insufficient`。
- 支持可选参考分布库与最接近模型排名；旧 v1 基线迁移为 `legacy_baseline` / `legacy_fingerprint`。
- 运行期元数据指纹与行为指纹 v2 分开显示。

### 新增：与 CodexPanel 1.2 半自动联动

- 读取 CodexPanel 当前账号缓存额度（较新时覆盖 Monitor 旧 rollout 额度）、`switch_log.json`、`meta.json` 与 `auth.json` 的 account_id/email（不读取/保存 Token、不写 auth）。
- 5h 剩余 ≤6% 进入「计划切号」：界面琥珀色横幅、暂停 Codex 自动重试（DSH 不影响，手动重试仍可）；额度回升 >10% 或检测到切号后解除。
- 切号检测支持 `auth.json` 身份变化与 `switch_log.json` 新增记录（15 秒内合并为一次事件）；切号后自动刷新额度、恢复自动重试、提示并显示绿色横幅。
- 状态持久化 `~/.codex/monitor-account-switch.json`；新增 `GET /api/account-switch`。
- 不做自动切号、不修改 `auth.json`。

### 性能 / 可观测性 / 运维

- `/api/state` 非截断跳过 scoped 重复构建；`/api/panel-context` 2.5 秒缓存并变更失效；模型目录前端缓存 60 秒并支持手动刷新；状态指纹活跃任务 0.1 秒短 TTL；`_fit_state` 增量字节跟踪；quota 扫描后台化。
- 新增 `/healthz`、`/readyz`、`/api/metrics`、`X-Request-Duration`、慢请求/错误 JSONL 指标（5MB 轮转 3 份）。
- 优雅退出 `POST /api/shutdown` + 信号处理；`ops/stop-monitor.ps1` 先优雅关闭再兜底强制。
- `ops/start-monitor.ps1` / `status` / `deploy-monitor.ps1`（备份、测试、安装、重启、verify、UI 冒烟、失败回滚）；日志按时间戳轮转保留 5 份。
- 独立 dashboard 与嵌入 HTTP 的端口归属修复：嵌入服务独占绑定；启动脚本识别嵌入监听并通过 `/api/shutdown` 释放后接管，不杀 MCP 进程。
- 响应写入捕获客户端断开（`ConnectionAbortedError` 等）避免 stderr 堆栈噪声。
- 模型菜单修复：`routeExecutor()` 统一驱动模型/档位/布局；GPT-6+ 过滤；加载去重。

### 低内存模式（可选）

- 新增 `plugin/lite_mcp.py`：轻量 stdio JSON-RPC MCP 传输层；通过 `--low-memory` 或 `ANTIGRAVITY_MONITOR_LOW_MEMORY=1` 启用。
- 51 个工具 inputSchema 与 SDK 模式逐字段一致，UI 资源读取一致；官方 MCP SDK 客户端握手/读资源/调用工具通过。
- 实测单 MCP 进程：77.0→45.8 MB 工作集，61.8→35.5 MB 私有提交（initialize + tools/list 后）。
- 新增 `tests/test_lite_mcp.py`；Python 测试增至 32 项。`install.py` 重建启动参数时保留 `--low-memory`。

### 测试与文档

- Python 单元测试 30 项、Node 测试 6 项、UI 冒烟、嵌入 MCP Apps 冒烟。
- 发布包文档：README / INSTALL / docs/OPTIMIZATIONS / docs/USAGE / docs/FAQ / docs/DISCLAIMER / SECURITY / 合成示例截图与示例工作区、示例 CodexPanel 状态。
- 发布包不包含任何本地数据、真实账号/Token、账本、日志、备份或真实截图。

### 已知限制

- 半自动联动不会自动切号，也不会阻止 CodexPanel 切号时关闭正在运行的 Codex 进程；正在执行的 Codex 任务可能被打断。
- 模型指纹 v2 的“谁换成了哪个模型”需要可选参考分布库；默认自基线只能判定相对漂移，阈值建议在真实模型上再校准。
- 审批策略只作用于执行器主动发出的原生 approval 请求；默认 `workspace-write` 下工作区内修改不会弹审批，只有越权/提权操作才会触发。
- 全自动切号尚未实现（需要 CodexPanel 本地 CLI 与 Monitor 排空协调）。
