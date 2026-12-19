# Monitor 1.1 常见问题（FAQ）

## 版本与安装

**Q1：项目版本 Monitor 1.1.0 与 2.8.6 是什么关系？**
本项目是基于开源 `antigravity-codex-monitor 2.8.6` 的本地增强分支。当前版本为 **Monitor 1.1.0**（`VERSION`、`plugin/plugin.json`、界面底部 `Monitor v1.1` 同步）；2.8.6 是上游兼容基线代号。

**Q2：发布包会不会带出我的账号、Token 或聊天记录？**
不会。发布包只包含源码、预编译 UI、文档、测试、示例和合成截图。它不包含 `accs/`、`auth.json`、账本 SQLite、会话 rollout、日志、备份、真实截图或 CodexPanel 本地数据。首次运行后数据只写入你本机（`~/.codex`、`%LOCALAPPDATA%\CodexPanel` 等）。

**Q3：安装后新按钮/新工具没有出现？**
Antigravity/DSH 中已经运行的旧 Monitor MCP 进程不会自动拥有新增工具。请重启 Antigravity 或重新加载/重连 Monitor 插件；独立浏览器面板刷新即可。

**Q4：安装/升级后需要做什么？**
重启 Antigravity/Monitor MCP；如需独立面板，重新运行 `ops\start-monitor.ps1` 或 `python -B plugin\dashboard_server.py --port 18423`。升级前建议备份 `%USERPROFILE%\.codex\antigravity-monitor.sqlite`；数据库 schema 会自动向前迁移。

## 模型与界面

**Q5：点了 DSH，为什么模型菜单还是 GPT？**
已在 1.0 修复：模型菜单、档位、模型标签按“下一次派单路由”显示。切 DSH 后应显示 DeepSeek 模型，切 Codex 才显示 GPT 模型。若仍异常，请确认页面已刷新/插件已重载。

**Q6：为什么 Codex 菜单里看不到 GPT-5.x？**
1.0 默认只展示 GPT 主版本 ≥6 的模型（如 GPT-6、6.1、6.2、6.3），隐藏 GPT-5.6/5.5 等旧版本；DSH 目录不受影响。这是前端过滤，不改变后端模型目录能力。

**Q7：「跟随配置」和某个具体模型怎么选？**
Codex 路由下选择「跟随配置」会沿用本地 Codex 配置的默认模型；选择具体模型则保存为该对话后续派单的覆盖设置。DSH 路由下从 DSH 目录选择具体模型。

**Q8：支持哪些权限模式？默认是什么？**
仅可查看（只读）、工作区内修改（默认）、完全权限。默认写任务在任务自己的工作区/工作树内可以读写修改，不需要审批；越出工作区、联网、提权时走原生审批。只有显式选择「完全权限」才是不弹审批的 `danger-full-access + never`。
完整说明见 [USAGE.md](USAGE.md#4-执行权限默认工作区内修改)。

**Q9：为什么选了「工作区内修改」/审批策略，却没看到审批卡片？**
审批策略只在执行器主动发出原生 approval 请求时生效。默认 `workspace-write + approvalPolicy=on-request`（Codex）/ `--permission-mode workspace-write --approval-policy ask`（DSH）下：
- 工作区内的普通读写在沙箱内直接执行，不会弹卡片；
- 越出工作区、联网、强制提权等请求才会触发原生审批，并进入审批策略。
- 选择「完全权限」后执行器不再请求审批，审批策略会被绕过。
另外，Codex 的本地原生审批请求是异步的：如果某个请求未被计入，请查看工具箱 → 审批策略的审计记录与任务卡片。

**Q10：审批策略有哪些模式？**
`ask_all`（默认全部需确认）、`auto_readonly`（保守只读命令自动放行，写入/未知转人工）、`auto_all`（全部自动放行）、`deny_all`（全部自动拒绝）；可设置超时秒数和超时动作（自动拒绝/继续等待）。只读分类很保守，遇到重定向、管道、`--output=`、`-fprint*`、`--pre=` 等一律不放行；无法识别的选项标签也不会猜。

## 切号 / CodexPanel 联动

**Q11：Monitor 会自己切号吗？**
不会。当前版本是**半自动**：只提醒、暂停 Codex 自动重试、检测到切号后刷新额度并恢复。切号由你在 CodexPanel 手动完成。全自动切号需要修改 CodexPanel 增加本地 CLI 并复用其切号锁/冷却/回滚逻辑，目前未实现。

**Q12：5h 额度到多少会提示计划切号？**
默认剩余 ≤ **6%** 时进入计划切号；剩余 > **10%** 或检测到切号后解除。可用环境变量 `ANTIGRAVITY_MONITOR_SWITCH_THRESHOLD`（默认 6）与 `ANTIGRAVITY_MONITOR_SWITCH_RELEASE`（默认 10）调整。

**Q13：切号时我该点 CodexPanel 的「切换」还是「切换并登录」？**
只用 Monitor（不需要打开 Codex 桌面端）时：等 Monitor 没有执行中的 Codex 任务后，在 CodexPanel 点 **「切换」**。CodexPanel 1.2 优化版会自动先优雅关闭运行中的 Codex/ChatGPT 客户端、换 `auth.json`、**不启动 Codex**；之后你在 Antigravity/Monitor 点“继续”或新派单时，Monitor 才会拉起新的 Codex CLI/app-server 子进程。
「切换并登录」用于需要顺带启动 Codex 桌面端的场景；它同样先关闭再切号，然后按 `launch_target_mode` 启动 Codex 桌面端。

**Q14：切号时正在跑任务会怎样？**
CodexPanel 会关闭运行中的 Codex 客户端，包括 Monitor 任务的 `codex.exe` 子进程，因此正在执行的 Codex 任务会被打断/失败。处于「计划切号」时 Monitor 已暂停 Codex 自动重试，切号后安全失败任务（无写副作用）可自动重试；已经改过文件的写任务不会自动重跑，会进入死信，需要人工确认。建议切号前等“运行中 0”。

**Q15：为什么切号后 Monitor 额度从 57% 变成 98%？**
Monitor 旧额度来自上一个账号的 rollout 记录；1.0 会读取 CodexPanel 当前账号缓存额度（如果更新），切号后旧额度自动失效。你看到的变化是新账号在 CodexPanel 中的缓存额度。如果 CodexPanel 的缓存也旧，下一次 Codex 任务产生新 rollout 后会更新。

**Q16：切号后需要重新打开 Codex 桌面端吗？**
不需要。Monitor 派单会按需启动 Codex CLI/app-server 后台进程读取新的 `~/.codex/auth.json`；Codex 桌面端保持关闭即可。若想使用桌面端，再手动打开或用「切换并登录」。

**Q17：切号前要做 compact 吗？**
看情况：
- 短对话/准备开新任务：不需要 compact，直接切号 + 新线程最省；
- 很长且要继续：最好在**旧账号还有足够额度和缓存时**先 compact（旧账号缓存热，compact 本身相对省；新账号接手短摘要，第一次冷缓存但输入量小）；
- 已经只剩 6% 或快耗尽：不要赌旧账号 compact（可能失败/耗掉最后额度），先切号，新账号再按需 compact 或开新线程。
切号会丢旧账号的服务端 prompt cache（“缓存 99%”会下降），但本地历史/账本不会丢。

**Q18：为什么切号后 Codex 进程不见了？是不是坏了？**
不是。普通「切换」切完不启动 Codex；Monitor 是“按需启动”：在 Monitor 点继续/新派单时才拉起 Codex CLI 子进程。独立 dashboard 和 Antigravity 仍在运行。

## 认证 / 指纹 / 自动重试

**Q19：指纹 v2 为什么显示 `collecting` / 基线为空？**
行为指纹 v2 需要前 2 次有效校准建立基线（`established` → `collecting`），第 3 次起才输出 `match/drift/suspect`。部署初期若上游超时/校准失败，基线会保持空；等上游恢复后再手动点「指纹校准 v2」补足 3 次。运行期元数据指纹的 `missing` 表示采样/上下文证据不足，不是 mismatch。

**Q20：指纹能判断“现在是哪个模型”吗？**
只有提供可选参考分布库（`~/.codex/monitor-model-fingerprint-references.json`）并命中时，才会给出最接近参考模型排名；没有参考库时只能判断“和自身基线像不像/是否漂移”。它是一种启发式统计信号，不是密码学身份证明；默认阈值建议在你的实际模型上多校准后再信。

**Q21：自动重试会不会把改过的文件再跑一遍？**
不会。写任务一旦出现命令或文件事件就立即进入死信，不会自动重试；只有无写副作用的失败（如 `capacity`、`rate_limit`、`network`、active writer 冲突、启动前失败）才会自动重试，且最多默认 3 次、指数退避；旧失败任务升级后直接进死信，不自动重跑。

**Q22：死信里有一条任务怎么办？**
打开「工具箱 → 重试·死信」，可点「立即重试」（会额外允许一次尝试）或「放弃」（从队列隐藏）。死信通常是写任务或不可重试错误；重试前先确认不会重复修改文件。

**Q23：为什么一直显示「租约：占用中/疑似僵死」？**
- 占用中是正常：Monitor 任务运行期间持有线程租约，每 8 秒心跳，30 秒过期；运行中不可手动释放，先中止任务。
- 疑似僵死：worker 心跳超过 TTL 且任务已结束/worker 已不在；可点「安全释放」。
- 写冲突：外部 Codex/DSH 桌面端或其他进程占用了同一线程；可「清除冲突提示」，或关闭外部占用后重试。租约查询有 1–2 秒缓存；若刚发生状态变化，等下一轮轮询或点刷新。
- 独立 dashboard 与嵌入模式不会双绑 18423；如怀疑端口被占，用 `ops\status-monitor.ps1` 查看监听者。

**Q24：安装后独立面板 (18423) 起不来？**
检查 18423 是否被别的程序占用；`ops\status-monitor.ps1` 应显示 `dashboard_server.py --port 18423`。如果只有旧的嵌入 HTTP 监听，`ops\start-monitor.ps1` 会请求它释放后再启动独立 dashboard；无关进程会被拒绝，不会误杀。


## 派单安全

**Q25：为什么我打开 Monitor 页面还不能派单？**
新对话默认「开启派单」，这是后端的硬门禁，不是 bug。请在 Monitor 面板顶部 Codex/DSH 选择器右侧点 `▶ 开启派单` 变成 `● 派单已开启`；仅对当前对话生效。只打开面板/只读查看不需要开启，但不会创建任何派单。

**Q26：开启了开关是不是就会自动派单？**
不会。开关只是允许；仍需你明确说“派给 Codex/DSH/用 Monitor”。开启后说“你直接做，不要派单”仍会直接做。想彻底禁止再点一次开关关闭。关闭时不会杀掉正在跑的任务；要停请说“中止当前派单”或点停止。

**Q27：未开启时模型硬要调用会怎样？**
后端直接拒绝，返回 `dispatch_gate_closed`；不创建 pending 任务、不弹执行器选择框、不自动打开 Monitor。当前对话的执行器切换、续派、自动重试也暂停；查看/诊断/审批回复/插队/中止/手动重试仍可用。
