---
name: monitor-dsh-orchestrator
description: >-
  Use when the user wants Codex/GPT to act as the planner/reviewer (the brain) and delegate
  implementation, investigation or other execution work to DeepSeek Harness (DSH) through the
  locally registered "monitor" MCP server. Covers DSH dispatch, progress polling, follow-up,
  steering, user-question handling and cancellation.
---

# Codex (brain) → Monitor MCP → DSH (hands)

Codex is the orchestrator: clarify the goal, split the work, write a precise brief, review
the result and verify it. DeepSeek Harness (DSH) does the actual execution through the
Monitor MCP server named `monitor`. Do not do substantial implementation work yourself when
the user asked to direct DSH.

## 1. Before dispatch

1. Confirm the Monitor MCP tools are available in this session (`open_codex_monitor`,
   `set_monitor_executor`, `get_dispatch_status`, `continue_monitor_dispatch`,
   `steer_monitor_dispatch`, `cancel_monitor_dispatch`, `reply_to_monitor_question`).
   If none are available, tell the user the `monitor` MCP server is not loaded and Codex
   should be restarted (it is registered in `~/.codex/config.toml` as `mcp_servers.monitor`).
2. Pick a stable ASCII `conversation_id` for this Codex orchestration and reuse it for every
   dispatch, status query and follow-up in this thread. Example: `codex-20261218-a1b2`.
   It must match `[A-Za-z0-9][A-Za-z0-9._:-]{0,127}`. Never pass an empty `conversation_id`.
3. Make sure the conversation is routed to DSH:
   - Call `set_monitor_executor` with `executor="dsh"`, `conversation_id=<id>`, and
     `cwd=<absolute project path>`.
   - If it fails with `首次派单时，请在弹窗中选择执行器` (Ask mode blocks tool-side choice for
     brand-new conversations), tell the user to open `http://127.0.0.1:18423/` → `⋯` →
     `新对话默认配置…` → set 执行器 to DSH → 保存, then retry once. Do not silently fall back
     to the Codex executor.
4. For each task write a brief: objective, allowed directory/files, constraints, acceptance
   commands/criteria. Use `mode="read-only"` for reviews/plans/investigation and
   `mode="write"` for changes. Set `effort` by complexity (`low`/`medium`/`high`/`xhigh`).
   Omit `dsh_model`, `codex_model`, `workspace_mode` unless the user explicitly asks or
   supplies a routing rule.
5. Use a fresh ASCII `dispatch_id` per task, e.g. `dsh-20261218-a1b2`. Reuse the same
   `dispatch_id` only to retry the identical delivery.

## 2. Dispatch

Call `open_codex_monitor` with:
- `conversation_id`, `dispatch_id`, `prompt`, `cwd` (absolute path)
- `mode` (`read-only` or `write`), `effort`
- leave `followup_mode` empty unless needed.

Read the returned receipt (structured content / JSON). Report the real executor and status.
If the receipt is `pending` or `running`, proceed to waiting; never submit the same task a
second time under a new `dispatch_id`.

For a long-running goal, pass `dsh_mode="goal"` with the objective as `prompt`, optionally
`goal_rounds` / `report_minutes`; otherwise omit. For DSH subagents, omit
`dsh_allow_subagents` unless the user wants a per-task override.

## 3. Wait, report and questions

- Check progress with `get_dispatch_status(dispatch_id=..., conversation_id=...)`.
  Poll at sensible intervals (e.g. every 20–30 seconds) or when the user asks; do not busy
  loop. The user can watch the same task in the Monitor page `http://127.0.0.1:18423/`.
- Statuses: `pending` / `running` / `completed` / `aborted` / `failed`. Pending questions
  appear in `pending_question` / `pending_questions`; `interaction_state="awaiting_user"`.
  Show the question and options to the user verbatim. Only after the user personally decides,
  call `reply_to_monitor_question` with `dispatch_id`, `question_id`, `reply_id`,
  `answers`, `conversation_id`, `attempt_id`, `expected_question_revision` from the pending
  question. Never answer for the user or approve on their behalf unless they explicitly told
  you the exact answer/approval.
- On a terminal status, read `final_message`. If `truncated` is true, read more with
  `get_dispatch_status(..., final_message_offset=..., final_message_limit=...)`. When it
  matters, verify the actual diff/tests yourself with shell tools before reporting success.
- State the actual executor (DSH), dispatch id, changed files, test results and any
  remaining issues. Do not claim success without a terminal status and verification.

## 4. Follow-up, steering and cancellation

- Follow-up on a finished dispatch (same DSH session/workdir):
  `continue_monitor_dispatch(parent_dispatch_id=<finished id>, reply=<user follow-up>,
  dispatch_id=<new child id>, conversation_id=<same id>)`.
- Correct a running task mid-flight:
  `steer_monitor_dispatch(dispatch_id=..., message=..., conversation_id=...,
  delivery_mode="steer" or "followup", fallback="continue" or "fail")`.
- Stop a pending/running task:
  `cancel_monitor_dispatch(dispatch_id=..., conversation_id=..., reason=...)`.
- To discover existing DSH sessions, use `list_dsh_sessions` / `read_dsh_session` (optional).

## 5. Rules

- Do not run Monitor CLI wrappers by hand, do not edit the Monitor SQLite ledger directly, and
  do not write `~/.codex/auth.json`.
- DSH consumes its own model quota; Codex quota is used only for this orchestration.
- Permissions: the Monitor conversation's write sandbox applies (default workspace-write).
  If DSH asks for elevated permission or asks a question, treat it as user-only decision.
- If the Monitor MCP server/tool fails, report the exact error to the user; do not pretend
  the DSH task ran.
