# Sample CodexPanel state（占位示例）

这里演示 Monitor 1.0 只读的 CodexPanel 状态文件格式，方便查看半自动联动如何判断额度、检测切号。

**所有内容都是虚构演示值：账号 `demo@example.com`、账号 ID `demo-account-id`、令牌 `DEMO_ONLY_NOT_A_REAL_TOKEN` 均非真实数据。**

## 与真实目录的对应

| 示例文件 | 真实本机位置（Windows） |
| --- | --- |
| `panel/meta.json` | `%LOCALAPPDATA%\CodexPanel\panel\meta.json` |
| `panel/switch_log.json` | `%LOCALAPPDATA%\CodexPanel\panel\switch_log.json` |
| `panel/settings.json` | `%LOCALAPPDATA%\CodexPanel\panel\settings.json` |
| `accounts/demo@example.com.json` | `%LOCALAPPDATA%\CodexPanel\accs\<account>.json` |

Monitor 实际读取时，会从当前 `~/.codex/auth.json` 取得 `tokens.account_id`，再到 `meta.json.accounts[account_id]` 取 `cached_5h_used` / `cached_quota_at` 等缓存字段；不会读取 Token 内容。示例中的 `switch_log` 用来说明账号切换前后 `to_id` / `ts` 的变化。

> 不要将本目录复制到真实的 `%LOCALAPPDATA%\CodexPanel`；真实账号请只由 CodexPanel 管理。
