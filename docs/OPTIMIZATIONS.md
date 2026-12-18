# Monitor 1.0 优化说明

本文按模块说明 Monitor 1.0.0 相对上游 `antigravity-codex-monitor 2.8.6` 的主要优化与修复，便于使用者、维护者与安全审查者快速了解改动范围。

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

- Python 30 项（含权限默认与 job 快照、阈值/迟滞、额度合并、切换检测/防重复、计划期 pause、租约生命周期/过期、审批只读/未知标签/超时、重试分类/死信/手动重试/启动失败死信等）。
- Node 6 项（bridge 协议分帧/缓冲/上限、sync 投影）。
- 浏览器 UI smoke（布局 320–1280、模型菜单、权限菜单、重试/审批抽屉等）。
- 嵌入 MCP Apps smoke（增量渲染焦点保持、懒渲染、待选择弹窗、问答、压缩、历史分页、完整文本、默认配置、删除预览、租约横幅/释放、重试抽屉、审批保存、模型路由、账号切换横幅）。


## 11. 低内存模式（可选，2026-12-18）

- 背景：`mcp` 2.3.0 SDK 的 `MCPServer` 导入会连带加载 `mcp_types`、Starlette、uvicorn、Auth/OAuth、客户端传输等；单独 import `mcp.server` 实测工作集 16.4 → 65.2 MB、私有 8.2 → 51.7 MB，而 Monitor 只需要 stdio JSON-RPC + 工具 + 一个 UI 资源。
- 新增 `plugin/lite_mcp.py`：轻量 `LiteMCPServer` / `CallToolResult` / `TextContent`：
  - 装饰器与 MCPServer 兼容（`tool` / `resource`）；用 Pydantic `create_model` 从函数签名 + `Annotated[..., Field]` 生成与 SDK 完全一致的 inputSchema（51 个工具逐字段比对 0 差异）；
  - stdio 换行分隔 JSON-RPC：initialize（协议版本协商：已知版本回显，其他回退 2025-11-25）、notifications/initialized、ping、tools/list、tools/call、resources/list、resources/read、resources/templates/list、prompts/list；
  - tools/call 在 daemon 线程执行（async 工具用 `asyncio.run`），不阻塞读循环；工具异常包装为 `isError: true` 结果；
  - 资源读取返回与 SDK 一致的 `{uri, mimeType, text, _meta}`；响应用 UTF-8 字节写出，避免 Windows 控制台编码问题。
- `plugin/server.py`：当 `ANTIGRAVITY_MONITOR_LOW_MEMORY=1` 或命令行 `--low-memory` 时用 `lite_mcp` 替代 `mcp.types` / `mcp.server`；默认行为不变（标准 SDK）。
- `install.py`：安装器在重建启动参数时保留 `--low-memory`（与 `--enable-http` 一样）；已安装 `mcp_config.json` 的 env 中可写 `ANTIGRAVITY_MONITOR_LOW_MEMORY=1`。
- Codex 侧可在 `~/.codex/config.toml` 的 `[mcp_servers.monitor].args` 加 `--low-memory`。
- 验证：新增 `tests/test_lite_mcp.py`（与 SDK 的 tools/resources 全量 JSON 对比；真实 stdio 握手、tools/list、resources/read、get_approval_policy、ping）；官方 `mcp` 客户端 `stdio_client + ClientSession` 成功初始化（协议协商到 2025-11-25）、列出 51 工具、读 UI 资源、调用工具；总 Python 测试 32 项通过。
- 内存（同一脚本同机测量，子进程真实私有/工作集）：
  - 标准：启动后 75.3 MB WS / 60.0 MB 私有；initialize + tools/list 后 77.0 MB / 61.8 MB；
  - 低内存：启动后 43.4 MB WS / 34.0 MB 私有；initialize + tools/list 后 45.8 MB / 35.5 MB；
  - 每 MCP 进程节省约 30 MB 工作集、26 MB 私有提交。
- 局限：低内存模式只覆盖 Monitor 当前用到的协议子集；不使用 SDK 的取消/进度/分页扩展；正式启用前已用官方 SDK 客户端验证，但宿主若依赖未实现的协议扩展会自动回退（去掉开关即可）。
