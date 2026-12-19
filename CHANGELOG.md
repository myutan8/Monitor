# Changelog

本项目基于 `antigravity-codex-monitor 2.8.6`（MIT，Lyl101010）做本地增强；当前发布版本为 **Monitor 1.1.0**（`VERSION` 与 `plugin/plugin.json` 同步为 `1.1.0`；2.8.6 是上游兼容基线代号）。

### 最新界面与审批修复

- 新版面板新增「导出整个对话 ZIP…」与侧栏右键「导出完整子会话 ZIP…」，复用 `session_export` 后端；支持附带原生日志，并显示导出条数与本地 ZIP 路径。
- 移除新版界面中的「经典界面」入口，保留 `/classic` 仅作隐藏回退地址；统一新版 UI 与 Monitor 图标。
- DSH 审批桥接传递 `approval_meta.tool_name/call_id` 结构化字段；`auto_readonly` 仅在工具名精确属于只读白名单（`read`、`read_image`、`glob`、`grep`）时自动放行，不根据问题文本猜测；`bash`/`pwsh`/写工具与缺失元数据仍转人工确认。
- 回归：Python 54 项、Node 26 项通过；最新安装版 1.1.0 已部署。

## [Unreleased] — opt/v1.1.0-goal

### 性能与稳定性

- 重试调度改为跨进程单主文件锁 + 只读预检：空闲 tick 不再打开 `BEGIN IMMEDIATE` 写事务，dashboard 与每个 MCP 进程只由获得锁的进程执行分析/重试（`plugin/orchestration.py`、`plugin/routing.py`）。
- 轮询指纹热路径优化：`codex_paths._resolved_home` 缓存路径解析、`state_database()` 按目录 mtime 缓存 `state_*.sqlite` 扫描、`routing.fingerprint()` 节流 `reap_interrupted()`（默认 2 秒，环境变量 `ANTIGRAVITY_MONITOR_FINGERPRINT_REAP_SECONDS` 可调）、指纹仅保留最近/活跃的 64 条已注册 rollout 路径（`plugin/dashboard_server.py`、`plugin/routing.py`、`plugin/codex_paths.py`）。
- 更新检查仓库从上游改为本 fork `myutan8/Monitor`，避免 1.1.0 安装被提示更新到上游 2.x 覆盖包（`plugin/updates.py`）。
- 状态重建优化：`/api/state` 在指纹计算已执行恢复后以 `reconciled=True` 调用 `build_state`，跳过重复 `reap_interrupted()`/`recover_launchers()`；`account_bridge._read_panel()` 按 meta/switch_log/settings 文件签名缓存 JSON 读取（`plugin/dashboard_server.py`、`plugin/account_bridge.py`）。
- 账号摘要缓存：`account_bridge._read_auth()` 按 `auth.json` 的 mtime/size/ctime 签名缓存只读摘要（不缓存 token），文件未变时避免重复解析（`plugin/account_bridge.py`）。
- 切号状态缓存：`account_bridge._load_state()` 按 `monitor-account-switch.json` 文件签名缓存解析结果，返回深拷贝防止调用方修改污染；`_save_state()` 写盘后立即失效缓存（`plugin/account_bridge.py`）。
- 大状态超出字节预算时，命令输出和文件 diff 只计算替换后缀的 JSON 字节差。首屏内容、裁剪顺序、历史分页和文本恢复逻辑保持不变。
- `/api/state` 的完整响应符合预算时，直接发送该次预算检查生成的 UTF-8 字节，避免重复序列化。超预算时仍按原规则裁剪并重新编码。

### 内存、原生日志与面板渲染（`9017e65` 至 `df2cbbe`）

- 代码块复制原文随 Markdown 缓存和可见轮次保留。连续替换 2,400 条含代码的合成回复后，Chrome 回收后的 JS 堆中位数从 21.04 降至 2.77 MiB。早期仍显示的代码块可继续复制。
- 摘要先匹配长行的字节标记，避免解码无关输出。165 份本机日志重新解析摘要的整批耗时中位数从 3.58 降至 1.40 秒。生成预览时只复制需改写的分支，完整日志与预览继续独立读取。
- 侧栏、头像和模型菜单同步设置内联图标，避免解析重复的大段图片字符串。50 个 DSH 会话、当前 25 轮的合成增量渲染与布局中位数从 35.6 降至 3.6 ms。
- 本轮 Python 51 项、Node 6 项通过。浏览器使用模拟宿主和临时 API 验证。测试范围、单会话边界、常驻内存和回滚步骤见[本地性能报告](docs/PERFORMANCE-PROFILE.md#memory-ui)。

### 本地合成负载对照（`e3c695a` 至 `752c6ec`）

- 8 个会话、800 个事件的回环 HTTP 请求中位数从 48.63 ms 降至 45.69 ms。8 个会话、1,920 个事件且含长文本时，从 129.78 ms 降至 113.85 ms。两项优化均在状态构建之后生效。
- 47 项 Python、6 项 Node 通过。对照条件、字节等价检查、待确认方案和回滚说明见[本地性能报告](docs/PERFORMANCE-PROFILE.md)。

### 实测（本机真实账本，v1.1.0 基线 vs opt 分支）

- `_compute_fingerprint_uncached`（20 次，清缓存）：中位数约 15.9–16.3 ms → 11.1–11.4 ms（约 -30%）。
- 预热后 state 重建路径（9 次，`reconciled=True`，即 `/api/state` 的实际路径）：中位数 29.53 ms → 18.77 ms，加入账号摘要/切号状态缓存后 18.04 ms（约 -39%）。
- 40 次空闲 `process_retry_tick(launch=False)`：写连接 40 → 0，总连接 80 → 80。
- 测试：42 项 Python + 6 项 Node 通过；真实账本已清空任务，独立 UI 冒烟依赖示例任务不适用于空账本；嵌入冒烟在最后一轮重跑时因测试环境 Chrome target unavailable 未完成（此前同一优化代码已通过一次），非功能断言失败。

### 说明

- 未修改 SQLite schema（仍为 23）、MCP 工具列表、HTTP 路由、配置格式与派单门禁语义。
- 唯一行为取舍：指纹死 worker 回收最坏延迟由每次轮询 ≤2 秒；已注册 rollout 指纹最多跟踪 64 条（运行中优先，其次最近更新），避免历史账本无限拖慢轮询。

## [1.1.0] - 2026-12-19

### 新增：对话级派单硬开关（默认关闭）

- 新增 `plugin/dispatch_gate.py`：按 `conversation_id` 保存到 `~/.codex/monitor-dispatch-gates.json`，默认关闭（缺失/损坏文件 fail closed），文件锁 + 原子写；不修改 SQLite schema。
- 面板顶部 Codex/DSH 选择器右侧新增开关 `▶ 开启派单` / `● 派单已开启`（窄屏 `开启` / `已开启`），仅当前对话生效；打开页面不算开启，模型不能自行开启（`set_dispatch_gate` 为 app-only）。
- 未开启时后端拒绝 `open_codex_monitor`、`set_monitor_executor`、`continue_monitor_dispatch` 及该对话自动重试；返回 `dispatch_gate_closed`，不创建 pending、不弹执行器选择框、不打开面板；查看/诊断/审批回复/steer/cancel/手动重试仍可用。
- 规则层与技能改为严格 opt-in：仅用户明确要求派单/交给 Codex 或 DSH/使用 Monitor 时才调用；普通实现、数据审计、批处理、脚本、审查、图表不会主动派单。
- 新增 app-only 工具 `set_dispatch_gate` 与 `POST /api/dispatch-gate`；`/api/panel-context` 返回 `dispatch_enabled`。

### 新增：会话/项目分组右键菜单

- 删除单条对话记录支持右键菜单 `⌫ 删除任务记录…`（复用删除预览 + 二次确认）；点击外部或 Esc 关闭。
- 文件夹分组右键 → `🧹 清空此分组的 Monitor 记录…`：只清理该分组在 Monitor 账本里的派单记录，不删磁盘文件夹/原生会话日志；带预览/确认 token/5 秒二次确认；运行中/待处理任务存在时拒绝。
- 新增 app-only 工具 `clear_project_records` 与 `POST /api/project/clear`。

### 修复与体验

- 模型/速度/工作区/执行权限弹层改为 `position:fixed` 由 `positionPopup` 锚定到触发 chip 正上方，修复偏移；权限菜单补充 Codex/DSH 实际参数映射提示与更准确描述。
- 侧边栏在 621–1080px 宽度打开时改为并排推挤主内容，不再遮挡聊天；≤620px 保留覆盖式抽屉。
- 插件显示名称改为 **Monitor**（内部 `name` 保持 `antigravity-codex-monitor` 兼容），自绘 Monitor 图标替换默认星形图标。
- 修复模型/推理档位按下一次派单路由显示、Codex 仅展示 GPT-6+、模型目录加载并发去重。
- 回退未采用的轻量 MCP 传输实验，统一恢复官方 `mcp` SDK（v2.3.0）；测试数 34 项 Python + 6 项 Node。

### 版本与文档

- `VERSION`、`plugin/plugin.json`、`plugin/scripts/monitor-view/package.json`、界面 `Monitor v1.1`、`/healthz` 统一为 `1.1.0`（兼容基线 `2.8.6` 保留在文档/`base_version` 中）。
- 更新 README / README.en / INSTALL / FAQ / USAGE / OPTIMIZATIONS / DISCLAIMER 与发布包说明。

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

### 对话级派单硬开关（默认关闭）

- 新增 `plugin/dispatch_gate.py`（按 conversation_id 保存到 `~/.codex/monitor-dispatch-gates.json`，默认关闭、fail closed、文件锁 + 原子写）。
- 新增 app-only MCP 工具 `set_dispatch_gate`（工具总数 52）与 `POST /api/dispatch-gate`；`/api/panel-context`/状态返回 `dispatch_enabled`。
- `routing.prepare` / `choose` / `continue_dispatch`、`server.open_codex_monitor` 接入硬门禁；`orchestration.process_retry_tick` 对关闭对话跳过自动重试；`open_codex_monitor` 返回 `code=dispatch_gate_closed`。
- 面板输入框底部新增 `开启派单/已开启` 开关；打开页面不算开启，必须点击；仅当前对话生效，重启保留。
- 规则与技能改为严格 opt-in：仅用户明确要求派单/交给 Codex 或 DSH/使用 Monitor 才调用；普通实现、数据审计、批处理、脚本、审查、图表不会主动派单。
- 新增 3 项单元测试（共 33 项 Python 通过）；嵌入/UI 冒烟覆盖 gate 切换与布局；MCP 探针验证关闭拒绝/开启可用。

### 测试与文档

- Python 单元测试 33 项、Node 测试 6 项、UI 冒烟、嵌入 MCP Apps 冒烟。
- 发布包文档：README / INSTALL / docs/OPTIMIZATIONS / docs/USAGE / docs/FAQ / docs/DISCLAIMER / SECURITY / 合成示例截图与示例工作区、示例 CodexPanel 状态。
- 发布包不包含任何本地数据、真实账号/Token、账本、日志、备份或真实截图。

### 已知限制

- 半自动联动不会自动切号，也不会阻止 CodexPanel 切号时关闭正在运行的 Codex 进程；正在执行的 Codex 任务可能被打断。
- 模型指纹 v2 的“谁换成了哪个模型”需要可选参考分布库；默认自基线只能判定相对漂移，阈值建议在真实模型上再校准。
- 审批策略只作用于执行器主动发出的原生 approval 请求；默认 `workspace-write` 下工作区内修改不会弹审批，只有越权/提权操作才会触发。
- 全自动切号尚未实现（需要 CodexPanel 本地 CLI 与 Monitor 排空协调）。

### 派单按钮位置与侧边栏

- 派单开关移到顶部 Codex/DSH 选择器右侧，标签改为动作式 `▶ 开启派单` / `● 派单已开启`（窄屏 `开启` / `已开启`）。
- 621–1080px 宽度打开对话列表改为并排推挤主内容，不再遮挡聊天；620px 以下保留抽屉覆盖。

### 显示名称与图标

- `plugin/plugin.json` 的 `displayName` 改为 `Monitor`（内部 `name` 保持 `antigravity-codex-monitor`，保证安装/升级/钩子兼容）。
- `server.py` 的 `PANE_META` entrypoints 标题及 `open_codex_monitor` 工具标题改为 `Monitor`。
- `plugin/assets/logo.svg` 替换为自绘 Monitor 图标（`plugin/ui/icons/monitor-icon-redrawn.svg`），不再使用默认四色星形图标。
- 需要重启 Antigravity / 重新加载插件后生效。

### 会话列表右键菜单

- 对话列表项右键弹出 `⌫ 删除任务记录…`，自动选中该会话并打开原有删除预览/二次确认流程；支持点击外部或 Esc 关闭。

### 文件夹分组右键清空

- 右键项目分组标题 → `🧹 清空此分组的 Monitor 记录…`：只清理 Monitor 账本该分组的派单记录，不删磁盘文件夹/原生会话日志；带预览与二次确认，运行中任务存在时拒绝。
- 新增 `clear_project_records`（app-only，工具总数 53）及 `POST /api/project/clear`。

### 弹层定位与权限提示

- 模型/速度/工作区/执行权限弹层改为 `position:fixed` 由 `positionPopup` 锚定到触发 chip 正上方，修复偏移与遮挡。
- 执行权限菜单补充 Codex/DSH 实际参数映射提示与更准确描述；DSH「自动审查 EXP」不在 Monitor 映射范围内，审批策略独立在工具箱设置。
