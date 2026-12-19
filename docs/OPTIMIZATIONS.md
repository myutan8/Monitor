# Monitor 1.1 优化说明

本文按模块说明 Monitor 1.1.0 相对上游 `antigravity-codex-monitor 2.8.6` 的主要优化与修复，便于使用者、维护者与安全审查者快速了解改动范围。

## 1. 前端渲染与交互

- **keyed 增量渲染**：消息列表按轮次 key 复用 DOM，只替换 `turnRenderSig` 变化的轮次；运行中轮询不再整表重建。
- **焦点/选区保护**：替换轮次前保存 `[data-q-text]`、`[data-q-option]` 或按钮焦点，替换后恢复输入值与光标。
- **新消息提示**：用户输入、滚动查看历史或关闭自动跟随时，新内容不抢滚动，显示「有新消息 ↓」。
- **懒渲染**：折叠的执行块不预渲染 `.exec-body`；单轮默认最近 120 条事件，支持本地展开与服务器历史分页。
- **Markdown 缓存**：`markdownToHtml` / 代码高亮结果按内容长度 + FNV hash 缓存（最多 80 条）。
- **弹窗体验**：焦点陷阱、关闭恢复焦点、`aria-labelledby/describedby`、≤460px 单列网格；测满载 6 秒二次确认；永久删除二次确认。
- **布局**：对话列最大宽度 900px；用户消息 `width: fit-content; max-width: 68%` 右对齐；助手回复去外框、纯文本排布；窄屏适配。
- **模型菜单**：模型/档位/底部标签与 `exec-dsh` 统一按下一次派单路由（`routeExecutor()`）；Codex 只显示 GPT 主版本 ≥6；DSH 显示 DSH 目录；加载并发去重；上下文变化时刷新已打开菜单。
- **工具箱**：诊断 / 桌面队列 / 重试·死信 / 审批策略 四个标签页；诊断区分元数据指纹与行为指纹 v2。
- **执行权限菜单**：输入框底部 Worktree 旁增加权限按钮（仅可查看 / 工作区内修改 / 完全权限），按对话保存、任务启动冻结快照。
- **租约横幅**与**计划切号横幅**：展示线程占用/心跳/冲突；额度 ≤6% 的切号提示与切号后 60 秒绿色提示。

## 2. 上下文与模型目录缓存

- 独立 HTTP 页面每 3 秒刷新 `/api/panel-context`（JSON 去重，变化才重渲染）；页面重新可见立即刷新。
- 后端 `/api/panel-context` 2.5 秒 TTL 缓存并返回副本；设置/执行器/工作区/权限/审批策略修改后立即失效。
- 模型目录前端缓存 60 秒，过期先展示旧缓存后台刷新；菜单提供「刷新模型目录」；切换对话重置缓存；in-flight Promise 去重。
- 状态指纹缓存 0.5 秒（`ANTIGRAVITY_MONITOR_FINGERPRINT_TTL`），存在 pending/running 任务时使用 0.1 秒短 TTL 的独立缓存键；包含 auth/CodexPanel 元数据签名以触发账号切换刷新。

## 3. 权限与审批

- `conversation_settings.write_sandbox` 默认 `workspace-write`；`jobs.write_sandbox` 冻结每个任务启动时的权限。
- Codex app-server：`read-only → read-only + on-request`；`workspace-write → workspace-write + on-request`；`full-access → danger-full-access + never`。
- DSH headless：`--permission-mode read-only/workspace-write/danger-full-access`，非 full-access 使用 `--approval-policy ask`，full-access 使用 `never`。
- Codex 回退脚本 `run-codex.ps1/.sh` 同步默认 `workspace-write` 并追加 `approval_policy=on-request`。
- `orchestration.py` 审批策略层：`ask_all`（默认）/`auto_readonly`/`auto_all`/`deny_all`；超时 `deny`/`wait`；`approval_audit` 记录。
- 只读分类采用保守白名单；禁止 shell 元字符、`--output=`、`-fprint*`、`-fls`、`--pre=` 等；无法识别的选项标签不自动提交、转人工确认。
- 审批超时由 Codex/DSH worker 循环与重试调度线程执行（0.9 秒节流）。

## 4. 线程租约 / 心跳（schema 22）

- 新增 `thread_leases`、`thread_lease_events`；8 秒心跳、30 秒 TTL；支持占位租约 → 原生线程迁移；结束释放。
- `thread 冲突`（active writer）记录为 `owner=external, state=conflict`；运行中的 Monitor 租约不可面板释放；僵死/冲突可安全释放或清除提示。
- 租约列表渲染在客户端本地计算 heartbeat/expires 是否僵死，避免 worker 停止后页面不刷新；`list_leases` 不再触发写事务，`expire_leases` 仅在存在真正过期候选时开写事务。
- `ops/start-monitor.ps1` 可识别并请求嵌入式 Monitor HTTP 监听 `/api/shutdown` 释放端口，随后启动独立 dashboard；`stop-monitor.ps1` 不会误杀 MCP 进程。

## 5. 自动重试 / 死信（schema 22）

- `jobs` 新增尝试次数、最大次数、下次重试、错误分类、失败阶段、`retry_state`、`dead_letter` 等字段。
- `orchestration.process_retry_tick` 每 5 秒：
  - 失败分类 `capacity / rate_limit / network / active_writer / resource_conflict / other`；
  - 只有无写副作用的失败才可自动重试；写任务出现 command/file_change 事件即死信；
  - 指数退避 30s 起、翻倍、上限 600s；启动失败最多 3 次；`attempt_count >= max_attempts` 死信；
  - 计划切号期间跳过 Codex 自动重试（保持 scheduled，`paused` 计数），DSH 不受影响。
- 历史失败任务升级时直接进入死信；手动重试允许额外一次，并被记录；放弃后隐藏。
- 面板轮次浮层 + 重试/死信 tab，支持立即重试/放弃。

## 6. 模型指纹 v2

- 探针提示只要求一行 JSON，`numbers` 为 300 个 1–9 随机整数；`extract` 校验数量/范围/单行 JSON 及键集合。
- `REFERENCE_RUNS=2`：第 1 个有效样本 `established`，第 2 个 `collecting`，第 3 个起对比基线 JSD；阈值 `DRIFT_JSD=0.025`、`SUSPECT_JSD=0.05`。
- 支持可选参考库 `~/.codex/monitor-model-fingerprint-references.json`（`{model: {digits: count-or-frequency}}`），报告 `nearest_models` 前 5 与 `reference_distance`。
- 旧 v1 基线/指纹迁移到 `legacy_baseline` / `legacy_fingerprint`；容量历史保留。指纹超时提高至 75 秒（300 整数输出）。

## 7. 半自动 CodexPanel 联动

- `account_bridge.py` 读取 CodexPanel `panel/meta.json`（按 account_id 取 `cached_5h_used`、`cached_week_used`、`cached_quota_at` 等）、`switch_log.json`、`settings.json`；读取 `~/.codex/auth.json` 的 account_id/email/plan（不读 Token、不写 auth）。
- 额度合并：CodexPanel 缓存较新则用其 5h/周窗口；切号后早于切换时间的旧 Monitor rollout 额度失效；合并结果与 `account_switch` 快照通过 `/api/state` 下发。
- 阈值默认 5h 剩余 ≤6% 触发计划，回升 >10% 解除（迟滞）；状态持久化 `~/.codex/monitor-account-switch.json`，文件锁 + 原子写。
- 切号检测：auth 身份变化或 switch_log 新记录；15 秒内合并为一次事件；清除计划、刷新额度、恢复重试、`switch_seq+1`。
- 前端横幅：计划切号（琥珀）/ 切换完成 60 秒（绿色）；toast 提示；quota tooltip 附加账号标签。
- 明确不做：不自动切号、不写/auth、不关闭 Codex；仅暂停 Codex 自动重试并提示用户到 CodexPanel 操作。

## 8. 性能、状态载荷与可观测性

- `/api/state`：全局 25 条快照未截断且非搜索时跳过 `add_conversation_tasks` 第二次构建。
- `state_payload._fit_state`：增量 `_json_len` 跟踪裁剪后大小，结构变更后重算，最终 `room` 精确；保留优先级与预算。
- quota 全目录扫描移入 daemon 线程（`monitor-quota-scan`），请求线程只读缓存；`force_scan` 同步。
- 新增 `/healthz`、`/readyz`、`/api/metrics`、`/api/account-switch`；响应头 `X-Request-Duration`；慢请求/错误/写冲突写 metrics JSONL（5MB 轮转 3 份）。
- `ops/deploy-monitor.ps1`：备份 → UI 构建 → Python/Node/PS 语法 → 单测 → 安装 → 优雅重启 → verify → UI 冒烟；失败回滚源码与插件；`ops/stop-monitor.ps1` 优雅退出优先；日志按时间戳轮转保留 5 份。
- 响应写入捕获客户端断开异常，避免 stderr 堆栈噪声；dashboard/嵌入 HTTP 独占绑定避免 Windows 双绑。

## 9. 修复清单（审计中发现并修复）

- 审批白名单 `git diff --output=`、`find -fprint`、`rg --pre=` 等写文件/执行参数被误判只读 → 已封堵。
- 自动审批遇到未知选项标签会猜测第一/最后选项 → 改为转人工确认。
- `list_leases` 每次 `/api/state` 开写事务 → 改为只读检查 + 候选过期才写。
- 僵死租约横幅不刷新 → 前端本地按心跳/过期判定 + 未变化轮询刷新。
- 嵌入模式 `save_approval_policy` 返回结构不一致 → 统一为 `{ok, policy, context}`；`ctxKeys` 补审批字段。
- 模型菜单 DSH/Codex 错位、GPT-5.x 泄漏、上下文晚到不刷新、并发加载竞态 → 已修复。
- 端口双监听（嵌入式 server.py 与独立 dashboard 同时绑定 18423）→ 独占绑定 + 多 listener 识别 + 接管逻辑；修复 `ops/monitor-common.ps1` 的 `Get-MonitorOwner`、`ops/start-monitor.ps1`、`ops/stop-monitor.ps1`。
- `ops/launch-monitor-hidden.vbs` 硬编码本机路径 → 改为按脚本位置动态定位；`ops/monitor-common.ps1` 同时支持工作区两层层级与发布包扁平布局。

## 10. 测试

- Python 33 项（含权限默认与 job 快照、阈值/迟滞、额度合并、切换检测/防重复、计划期 pause、租约生命周期/过期、审批只读/未知标签/超时、重试分类/死信/手动重试/启动失败死信等）。
- Node 6 项（bridge 协议分帧/缓冲/上限、sync 投影）。
- 浏览器 UI smoke（布局 320–1280、模型菜单、权限菜单、重试/审批抽屉等）。
- 嵌入 MCP Apps smoke（增量渲染焦点保持、懒渲染、待选择弹窗、问答、压缩、历史分页、完整文本、默认配置、删除预览、租约横幅/释放、重试抽屉、审批保存、模型路由、账号切换横幅）。


## 11. 对话级派单硬开关（默认关闭，2026-12-19）

- 背景：仅靠提示词规则无法 100% 防止模型误解后主动调用 `open_codex_monitor`；用户希望“在某个对话里手动启动 Monitor 后才允许派单”。
- 新增 `plugin/dispatch_gate.py`：按 `conversation_id` 记录开关状态，默认关闭（缺失/损坏文件 fail closed）；状态保存到 `~/.codex/monitor-dispatch-gates.json`（文件锁 + 原子替换，不影响 SQLite schema）。`DispatchGateClosed` 带 `code = "dispatch_gate_closed"`。
- 后端硬门禁：
  - `routing.prepare`、`routing.choose`、`routing.continue_dispatch` 顶部 `require_enabled(conversation)`；`server.open_codex_monitor` 在 prompt/空打开分支前先检查，返回 `isError` 与 `{error, code: "dispatch_gate_closed", dispatch_enabled: false}`；不创建 pending、不弹执行器选择、不打开面板。
  - `orchestration.process_retry_tick` 对 gate 关闭的对话跳过自动重试（summary.paused 计数，保持 scheduled）；手动重试/放弃仍可用。
  - `routing.context_with_cli` 返回 `dispatch_enabled`（异常时 fail closed 为 false）；`app-template` 的 `ctxKeys` 同步。
- 面板/API：
  - app-only MCP 工具 `set_dispatch_gate(conversation_id, enabled)`（`meta.ui.visibility=["app"]`，仅面板可调用）；返回 `{ok, conversation_id, dispatch_enabled, updated_ms, context}`。
  - `POST /api/dispatch-gate`（JSON `{conversation_id, enabled}`，需 `X-Monitor-Action: dispatch_gate` 与同源 Origin）；成功后 `invalidate_panel_context()` 并返回最新 context。
  - 顶部 Codex/DSH 选择器右侧新增 `#dispatchGateBtn`：`▶ 开启派单` / `● 派单已开启`；点击调用相应 transport，toast 提示，状态随轮询同步。打开 Monitor 页面不算开启；只读查看/诊断不需要开启。
  - 检查过 320–1280 宽度：放在顶部 Codex/DSH 选择器右侧；720px 以下标签缩短为「开启 / 已开启」，320–1280px 均无横向溢出。
- 语义：关闭阻止新派单、执行器切换、续派、自动重试；已有运行任务不杀，查看/回答审批问题/steer/cancel/手动重试保留；开启后仍须用户明确要求才派单。
- 规则层（已安装插件 + 发布包同步）：`plugin/rules/AGENTS.md` 和 `monitor-dispatch/SKILL.md` 明确 **strictly opt-in**，删除“无需用户提醒、默认主动派单”的措辞；普通任务（实现、数据审计、批处理、脚本、审查、图表）不得触发 Monitor 工具。
- 测试：新增单元测试 `test_dispatch_gate_defaults_closed_and_persists_per_conversation`、`test_dispatch_gate_blocks_new_dispatch_switch_and_continue`、`test_retry_tick_respects_dispatch_gate`；Python 33 项通过。嵌入冒烟新增 `set_dispatch_gate` 开关交互（开启→关闭→再开启）；UI 冒烟在 `ui-console-selftest` 上通过 HTTP 临时开启以验证执行器切换，结束后关闭，320px 布局无溢出；MCP stdio 探针验证关闭时 `open_codex_monitor`/`set_monitor_executor` 返回 `dispatch_gate_closed` 且不产生任务，开启后 `open_codex_monitor` 返回 pending、上下文 `dispatch_enabled=true`；工具总数 52。
- 实测（部署后）：`/api/panel-context` 默认 `dispatch_enabled=false`；POST 开启/关闭返回并刷新 context 正确；`html_bytes=454277`、`tools=52`；18423 正常。


### 11.1 按钮位置与侧边栏布局调整（2026-12-19）

- 派单开关移到顶部 **Codex/DSH 选择器右侧**；关闭时显示 `▶ 开启派单`（≤720px 显示 `▶ 开启`），开启显示 `● 派单已开启`（≤720px 显示 `● 已开启`），颜色区分可操作状态。
- 修复窄容器侧边栏遮挡：在 621–1080px 宽度，打开对话列表时 `.app.rail-open` 改为 `grid-template-columns: 240px minmax(0,1fr)`，侧栏参与网格布局把主内容推到右边（不再 `position:absolute` 覆盖、隐藏遮罩与阴影）；≤620px 才保留抽屉覆盖。UI 冒烟在 900/680px 打开侧栏断言 `main.left >= rail.right - 1` 且无横向溢出；320/480px 保持原有移动端行为。
- 构建产物 `app.html` 454,277 字节；部署备份 `runtime/backups/deploy-20261219-020139`。

### 11.2 显示名称与图标（2026-12-19）

- `plugin/plugin.json`：`displayName` 从 `antigravity-codex-monitor` 改为 `Monitor`；`name` 保持不变（安装器/技能/hook 兼容）。
- `server.py`：`PANE_META` 中 `aux_pane`/`global` entrypoint title 改为 `Monitor`；`open_codex_monitor` 工具 title 改为 `Monitor`；内部 MCP server name/ APP_URI 保持不变。
- `plugin/assets/logo.svg` 用 `plugin/ui/icons/monitor-icon-redrawn.svg` 覆盖（与 Monitor UI 左上角品牌图标一致）；发布包同步。
- 需重启/重载 Antigravity 插件后可见新名称与图标。

### 11.3 会话右键删除菜单（2026-12-19）

- 侧栏 `.session` 项监听 `contextmenu`：右键阻止默认菜单，在鼠标位置显示固定定位的 `#sessionContextMenu`（含会话标题和 `⌫ 删除任务记录…`），点击外部/Esc/其它菜单时关闭。
- 点击右键菜单项先 `selectSession(会话, 对话)` 选中该条，再打开原有删除预览弹窗（范围计算 + 二次确认不变），复用现有删除逻辑。
- 冒烟测试覆盖：UI 冒烟在真实页面右键打开/点击外部关闭；嵌入冒烟右键菜单出现并点击后成功出现删除预览弹窗（`确认永久删除`）；`html_bytes=456551`，部署备份 `deploy-20261219-023935`。

### 11.4 右键清空项目分组记录（2026-12-19）

- 后台：`conversation_delete.clear_project_records(project_key, confirmation, resolve)`：按 job 的有效工作目录经 `repo_identity` 映射到 project_key，聚合该分组的全部 jobs；存在 pending/running 或 deleting_sessions 时拒绝；preview 返回 `{confirmation,count}`，确认校验 token 后复用 `finish_deletion` 仅删除 Monitor 账本记录（jobs/job_events、回执索引等），不调用 `delete_codex`/`delete_dsh`，不删除磁盘文件或原生日志。
- 接口：`POST /api/project/clear`（同源 + `X-Monitor-Action: project_clear`，JSON `{project_key, confirmation}`）；app-only MCP 工具 `clear_project_records` 走同一函数（工具总数 53）。
- 面板：右键 `.proj-head` 弹出同一上下文菜单 → `🧹 清空此分组的 Monitor 记录…` → 预览弹窗说明“只删 Monitor 账本、不删磁盘/原生日志” → 二次确认（5 秒内再次点击）。删光后分组自动消失；`conversation:` 类自定义分组禁用该操作并提示。
- 测试：Python 34 项通过（新增 `test_clear_project_records_preview_confirm_and_safety`：预览计数、错误 token、正确删除、其他分组保留、运行中分组拒绝）；UI 冒烟验证文件夹右键菜单打开/关闭；嵌入冒烟验证预览→二次确认→调用 `clear_project_records` 完成。
