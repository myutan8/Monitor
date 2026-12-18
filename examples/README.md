# examples（合成示例，不含真实数据）

本目录仅用于展示目录结构、示例工作区和 Monitor ↔ CodexPanel 的数据格式。**其中所有账号、令牌、路径、额度数字都是占位演示值，不能用于登录、导入真实客户端或测试真实账号。**

## 目录

- `sample-workspace/`：一个最小的示例项目，可把 Monitor 工作区指向它进行界面演示/功能试用。
- `sample-codexpanel/`：CodexPanel 1.2 的本地状态格式示例：
  - `panel/meta.json`：账号额度缓存（`cached_5h_used` 等）；
  - `panel/switch_log.json`：切号记录；
  - `panel/settings.json`：与自动关闭相关的设置示例；
  - `accounts/demo@example.com.json`：账号快照的占位结构（令牌均为 `DEMO_ONLY_NOT_A_REAL_TOKEN`）。
- `codex-delegation-rule.md`：可选的 Codex 委托规则示例。

## 安全提醒

- 不要把这些示例文件复制到真实的 `%LOCALAPPDATA%\CodexPanel` 或 `%USERPROFILE%\.codex` 目录里冒充真实账号。
- 真实账号快照请只由 CodexPanel 自己管理，并且永远不要提交到 Git。
