"""Orchestration layer for Monitor: thread leases, approval policy, retry/dead-letter.

This module keeps the policy rules and background helpers separate from the main
routing transaction helpers so workers can call them between transactions.
Schema 22 in routing.py defines the tables used here.
"""
from collections import Counter
import json
import os
import re
import sqlite3
import threading
import time
import uuid

import routing
from monitor_language import localize


# ---------------------------------------------------------------------------
# Thread leases / heartbeats
# ---------------------------------------------------------------------------
LEASE_TTL_MS = 30_000
LEASE_HEARTBEAT_MS = max(2_000, int(os.environ.get("ANTIGRAVITY_MONITOR_LEASE_HEARTBEAT_MS", "8000")))
LEASE_OWNERS = {"monitor": "Monitor", "external": "外部应用"}


def _now():
    return routing.now_ms()


def lease_thread_for_job(job):
    try:
        trace = json.loads(job["trace"] or "{}") if "trace" in job.keys() else {}
    except (TypeError, ValueError):
        trace = {}
    native = job["native_session_id"] if "native_session_id" in job.keys() else None
    return native or trace.get("session_id") or job["resume"] or job["id"]


def _lease_event(db, thread_id, kind, *, executor="", owner="", dispatch_id="", conversation="", detail=""):
    db.execute("""INSERT INTO thread_lease_events(thread_id,executor,kind,owner,dispatch_id,conversation,detail,created_ms)
                  VALUES (?,?,?,?,?,?,?,?)""",
               (thread_id, executor or "", kind, owner or "", dispatch_id or "", conversation or "", (detail or "")[:500], _now()))


def acquire_lease(db, thread_id, executor, dispatch_id, attempt_id, conversation, *, owner="monitor", pid=None,
                  ttl_ms=LEASE_TTL_MS, note=""):
    now = _now()
    db.execute("""INSERT INTO thread_leases(thread_id,executor,owner,dispatch_id,attempt_id,conversation,pid,
                  acquired_ms,heartbeat_ms,expires_ms,state,note) VALUES (?,?,?,?,?,?,?,?,?,?,'active',?)
        ON CONFLICT(thread_id) DO UPDATE SET
            executor=excluded.executor, owner=excluded.owner, dispatch_id=excluded.dispatch_id,
            attempt_id=excluded.attempt_id, conversation=excluded.conversation, pid=excluded.pid,
            acquired_ms=CASE WHEN thread_leases.dispatch_id IS excluded.dispatch_id
                                  AND thread_leases.attempt_id IS excluded.attempt_id
                             THEN thread_leases.acquired_ms ELSE excluded.acquired_ms END,
            heartbeat_ms=excluded.heartbeat_ms, expires_ms=excluded.expires_ms,
            state='active', note=excluded.note""",
               (thread_id, executor or "", owner, dispatch_id or "", attempt_id, conversation or "", pid,
                now, now, now + ttl_ms, (note or "")[:300]))
    _lease_event(db, thread_id, "acquired", executor=executor, owner=owner, dispatch_id=dispatch_id,
                 conversation=conversation)
    return True


def heartbeat_lease(db, thread_id, dispatch_id, attempt_id, *, pid=None, ttl_ms=LEASE_TTL_MS):
    now = _now()
    changed = db.execute("""UPDATE thread_leases SET heartbeat_ms=?,expires_ms=?,pid=coalesce(?,pid),state='active'
        WHERE thread_id=? AND dispatch_id=? AND attempt_id IS ? AND state='active'""",
                         (now, now + ttl_ms, pid, thread_id, dispatch_id, attempt_id))
    return bool(changed.rowcount)


def release_lease(db, thread_id, dispatch_id, attempt_id, *, note="released"):
    row = db.execute("SELECT * FROM thread_leases WHERE thread_id=?", (thread_id,)).fetchone()
    if not row:
        return False
    if row["dispatch_id"] != dispatch_id or (attempt_id is not None and row["attempt_id"] != attempt_id):
        return False
    if row["state"] == "conflict":
        return False  # Conflict notices stay visible until dismissed or the next attempt.
    if row["state"] != "active":
        return False
    db.execute("UPDATE thread_leases SET state='released', note=? WHERE thread_id=?", (note, thread_id))
    _lease_event(db, thread_id, "released", executor=row["executor"], owner=row["owner"],
                 dispatch_id=row["dispatch_id"], conversation=row["conversation"], detail=note)
    return True


def record_writer_conflict(job, text, trace=None):
    """Record an active-writer conflict reported by Codex/DSH as an external lease."""
    if not re.search(r"already has an active writer|already owned by an active write handle|active writer",
                     str(text or ""), re.I):
        return False
    trace = trace if isinstance(trace, dict) else {}
    thread_id = lease_thread_for_job(job) if trace.get("session_id") is None else (trace.get("session_id") or lease_thread_for_job(job))
    try:
        with routing.connection(True) as db:
            if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 22:
                return False
            # Do not overwrite a live Monitor lease owned by this very attempt.
            live = db.execute("SELECT * FROM thread_leases WHERE thread_id=?", (thread_id,)).fetchone()
            if live and live["state"] == "active" and live["dispatch_id"] == job["id"] and live["attempt_id"] == job["attempt_id"]:
                return False
            acquire_lease(db, thread_id, job["executor"], job["id"], job["attempt_id"], job["conversation"],
                          owner="external", pid=None, note=(str(text) or "")[:500])
            db.execute("UPDATE thread_leases SET state='conflict', heartbeat_ms=?,expires_ms=? WHERE thread_id=?",
                       (_now(), _now() + LEASE_TTL_MS, thread_id))
            _lease_event(db, thread_id, "conflict", executor=job["executor"], owner="external",
                         dispatch_id=job["id"], conversation=job["conversation"], detail=str(text)[:500])
        return True
    except (OSError, sqlite3.Error):
        return False


def expire_leases():
    try:
        now = _now()
        with routing.connection() as db:
            if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 22:
                return 0
            rows = db.execute("""SELECT l.thread_id,l.executor,l.owner,l.dispatch_id,l.attempt_id,l.conversation,
                    l.heartbeat_ms,j.status AS job_status,j.attempt_id AS job_attempt
                FROM thread_leases l LEFT JOIN jobs j ON j.id=l.dispatch_id
                WHERE l.state='active' AND l.heartbeat_ms < ?""", (now - LEASE_TTL_MS,)).fetchall()
        candidates = [row for row in rows
                      if row["job_status"] != "running" or row["job_attempt"] != row["attempt_id"]]
        if not candidates:
            return 0
        expired = 0
        with routing.connection(True) as db:
            for row in candidates:
                changed = db.execute("""UPDATE thread_leases SET state='expired', note='job ended without release'
                    WHERE thread_id=? AND state='active' AND heartbeat_ms=?""",
                                     (row["thread_id"], row["heartbeat_ms"]))
                if changed.rowcount:
                    _lease_event(db, row["thread_id"], "expired", executor=row["executor"], owner=row["owner"],
                                 dispatch_id=row["dispatch_id"], conversation=row["conversation"], detail="lease expired")
                    expired += 1
        return expired
    except (OSError, sqlite3.Error):
        return 0


def list_leases(conversation=""):
    try:
        with routing.connection() as db:
            if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 22:
                return []
            if conversation:
                rows = db.execute("""SELECT * FROM thread_leases WHERE state IN ('active','conflict')
                    AND (conversation=? OR conversation IS NULL OR conversation='') ORDER BY state DESC, heartbeat_ms DESC""",
                                  (conversation,)).fetchall()
            else:
                rows = db.execute("SELECT * FROM thread_leases WHERE state IN ('active','conflict') ORDER BY heartbeat_ms DESC").fetchall()
    except (OSError, sqlite3.Error):
        return []
    now = _now()
    result = []
    for row in rows:
        heartbeat_ms = row["heartbeat_ms"] or 0
        stale = row["state"] == "active" and (now - heartbeat_ms > LEASE_TTL_MS or (row["expires_ms"] or 0) < now)
        result.append({
            "thread_id": row["thread_id"], "executor": row["executor"], "owner": row["owner"],
            "owner_label": LEASE_OWNERS.get(row["owner"], row["owner"]),
            "dispatch_id": row["dispatch_id"], "attempt_id": row["attempt_id"],
            "conversation": row["conversation"], "pid": row["pid"],
            "acquired_ms": row["acquired_ms"], "heartbeat_ms": heartbeat_ms,
            "expires_ms": row["expires_ms"], "state": row["state"],
            "stale": bool(stale), "heartbeat_age_ms": max(0, now - heartbeat_ms) if heartbeat_ms else None,
            "note": row["note"] or "",
        })
    return result


def lease_snapshot():
    try:
        with routing.connection() as db:
            if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 22:
                return ()
            rows = db.execute("SELECT thread_id,state,owner,dispatch_id,heartbeat_ms FROM thread_leases WHERE state IN ('active','conflict')").fetchall()
            return tuple(sorted((r[0], r[1], r[2] or "", r[3] or "", r[4] or 0) for r in rows))
    except (OSError, sqlite3.Error):
        return ()


def release_lease_safe(thread_id, conversation=""):
    thread_id = str(thread_id or "").strip()
    if not thread_id:
        raise ValueError(localize("缺少线程 ID"))
    with routing.connection(True) as db:
        if db is None:
            raise ValueError(localize("账本尚未创建"))
        row = db.execute("SELECT * FROM thread_leases WHERE thread_id=?", (thread_id,)).fetchone()
        if not row or row["state"] not in ("active", "conflict"):
            raise ValueError(localize("该线程没有活动租约"))
        if conversation and row["conversation"] and row["conversation"] != conversation:
            raise ValueError(localize("该租约不属于当前对话"))
        now = _now()
        stale = now - (row["heartbeat_ms"] or 0) > LEASE_TTL_MS or (row["expires_ms"] or 0) < now
        if row["state"] == "conflict":
            db.execute("UPDATE thread_leases SET state='released', note='conflict notice dismissed by user' WHERE thread_id=?", (thread_id,))
            _lease_event(db, thread_id, "dismissed_conflict", executor=row["executor"], owner=row["owner"],
                         dispatch_id=row["dispatch_id"], conversation=row["conversation"], detail="dismissed by user")
            return {"ok": True, "released": True, "was_conflict": True, "stale": True}
        job = db.execute("SELECT status,attempt_id,trace FROM jobs WHERE id=?", (row["dispatch_id"],)).fetchone()
        if job and job["status"] == "running" and job["attempt_id"] == row["attempt_id"]:
            try:
                trace = json.loads(job["trace"] or "{}")
            except (TypeError, ValueError):
                trace = {}
            worker_pid = trace.get("worker") or trace.get("launch_pid")
            alive = bool(worker_pid and routing.worker_alive(worker_pid))
            if alive or not stale:
                raise ValueError(localize("Monitor 工作进程仍在运行且心跳正常，请先中止该任务再释放租约"))
        db.execute("UPDATE thread_leases SET state='released', note='stale lease released by user' WHERE thread_id=?", (thread_id,))
        _lease_event(db, thread_id, "released_stale", executor=row["executor"], owner=row["owner"],
                     dispatch_id=row["dispatch_id"], conversation=row["conversation"], detail="released by user")
        return {"ok": True, "released": True, "stale": bool(stale)}


# ---------------------------------------------------------------------------
# Approval policy
# ---------------------------------------------------------------------------
APPROVAL_MODES = ("ask_all", "auto_readonly", "auto_all", "deny_all")
APPROVAL_MODE_LABELS = {
    "ask_all": "全部需确认",
    "auto_readonly": "只读自动放行，写入需确认",
    "auto_all": "全部自动放行",
    "deny_all": "全部自动拒绝",
}
APPROVAL_TIMEOUT_ACTIONS = ("deny", "wait")
APPROVAL_DEFAULT_POLICY = {"mode": "ask_all", "timeout_s": 0, "timeout_action": "deny"}


class ApprovalOptionError(ValueError):
    """Approval options are not the recognized allow/deny labels; never guess."""
_READONLY_SIMPLE = {
    "ls", "dir", "get-childitem", "gci", "cat", "type", "get-content", "gc", "pwd", "get-location", "gl",
    "head", "tail", "findstr", "rg", "grep", "select-string", "echo", "write-output", "whoami", "hostname",
    "where", "which", "tree", "wc", "printenv",
}
_READONLY_GIT = {"status", "diff", "log", "show", "rev-parse", "ls-files", "blame", "describe", "shortlog"}
_READONLY_FLAGS = {"--version", "-v", "-V"}
_SHELL_META = re.compile(r"[;&|<>`$(){}\n\r]")


def _policy_from_db(db, conversation):
    if db is None:
        return dict(APPROVAL_DEFAULT_POLICY)
    try:
        if db.execute("PRAGMA user_version").fetchone()[0] < 22:
            return dict(APPROVAL_DEFAULT_POLICY)
        row = db.execute("""SELECT approval_mode,approval_timeout_s,approval_timeout_action
            FROM conversation_settings WHERE conversation=?""", (conversation,)).fetchone()
        if row:
            return {"mode": row["approval_mode"] or "ask_all",
                    "timeout_s": max(0, int(row["approval_timeout_s"] or 0)),
                    "timeout_action": row["approval_timeout_action"] or "deny"}
    except (OSError, sqlite3.Error, ValueError):
        pass
    return dict(APPROVAL_DEFAULT_POLICY)


def get_approval_policy(conversation=""):
    with routing.connection() as db:
        return _policy_from_db(db, conversation)


def save_approval_policy(conversation, mode=None, timeout_s=0, timeout_action="deny"):
    conversation = routing.identity(conversation)
    mode = (mode or "ask_all").strip().lower()
    if mode not in APPROVAL_MODES:
        raise ValueError(localize("无效的审批策略"))
    try:
        timeout_s = int(timeout_s or 0)
    except (TypeError, ValueError):
        raise ValueError(localize("审批超时秒数无效"))
    if timeout_s < 0 or timeout_s > 86400:
        raise ValueError(localize("审批超时秒数需在 0–86400 之间"))
    timeout_action = (timeout_action or "deny").strip().lower()
    if timeout_action not in APPROVAL_TIMEOUT_ACTIONS:
        raise ValueError(localize("无效的审批超时动作"))
    if timeout_s == 0:
        timeout_action = "wait"
    with routing.connection(True) as db:
        db.execute("""INSERT INTO conversation_settings(conversation,approval_mode,approval_timeout_s,approval_timeout_action)
                      VALUES (?,?,?,?) ON CONFLICT(conversation) DO UPDATE SET
                      approval_mode=excluded.approval_mode, approval_timeout_s=excluded.approval_timeout_s,
                      approval_timeout_action=excluded.approval_timeout_action""",
                   (conversation, mode, timeout_s, timeout_action))
    return approval_policy_payload(conversation)


def _audit(conversation, dispatch_id, question_id, policy, risk, action, reason, detail=""):
    try:
        with routing.connection(True) as db:
            if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 22:
                return
            exists = db.execute("""SELECT 1 FROM approval_audit
                WHERE dispatch_id=? AND question_id=? AND action=? LIMIT 1""",
                                (dispatch_id or "", question_id or "", action)).fetchone()
            if exists:
                return
            db.execute("""INSERT INTO approval_audit(conversation,dispatch_id,question_id,policy,risk,action,reason,detail,created_ms)
                          VALUES (?,?,?,?,?,?,?,?,?)""",
                       (conversation or "", dispatch_id or "", question_id or "", policy or "", risk or "", action,
                        (reason or "")[:300], (detail or "")[:500], _now()))
    except (OSError, sqlite3.Error):
        pass


def list_approval_audit(conversation="", limit=30):
    try:
        with routing.connection() as db:
            if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 22:
                return []
            if conversation:
                rows = db.execute("""SELECT * FROM approval_audit WHERE conversation=?
                    ORDER BY created_ms DESC, id DESC LIMIT ?""", (conversation, limit)).fetchall()
            else:
                rows = db.execute("SELECT * FROM approval_audit ORDER BY created_ms DESC, id DESC LIMIT ?", (limit,)).fetchall()
            return [dict(row) for row in rows]
    except (OSError, sqlite3.Error):
        return []


def approval_policy_payload(conversation=""):
    conversation = routing.identity(conversation) if conversation else ""
    policy = get_approval_policy(conversation)
    return {"conversation_id": conversation, "mode": policy["mode"], "timeout_s": policy["timeout_s"],
            "timeout_action": policy["timeout_action"], "modes": list(APPROVAL_MODES),
            "mode_labels": APPROVAL_MODE_LABELS, "audit": list_approval_audit(conversation)}


def _split_command(command):
    return [token.strip("\"'") for token in re.findall(r'"[^"]*"|\'[^\']*\'|\S+', command or "")]


def is_readonly_command(command):
    if isinstance(command, (list, tuple)):
        command = " ".join(str(part) for part in command)
    command = str(command or "").strip()
    if not command or _SHELL_META.search(command):
        return False
    tokens = _split_command(command)
    if not tokens:
        return False
    first = os.path.basename(tokens[0]).lower()
    if first.endswith(".exe"):
        first = first[:-4]
    args = tokens[1:]
    lowered = {re.sub(r"^[-/]+", "-", arg).lower() for arg in args}
    if any(arg.lower() in ("-exec", "-delete", "-ok", "--pre", "--output", "-o", "--output-document")
           or arg.lower().startswith(("--output=", "--pre=", "-fprint", "-fls", "-fprintf"))
           for arg in args):
        return False
    if ".." in tokens[0] or tokens[0].startswith("~"):
        return False
    if first in _READONLY_SIMPLE:
        return first not in ("rg", "grep", "findstr", "select-string") or not any(arg.startswith("--pre") for arg in args)
    if first == "find":
        return True
    if first == "git":
        return bool(args) and args[0].lower() in _READONLY_GIT
    if first in ("python", "python3", "py", "node", "codex"):
        return len(args) == 1 and args[0] in _READONLY_FLAGS
    return False


_DSH_READONLY_TOOLS = frozenset({"read", "read_image", "glob", "grep"})


def classify_approval_risk(row):
    try:
        payload = json.loads(row["payload_json"] or "{}")
    except (TypeError, ValueError):
        payload = {}
    if row["kind"] != "approval":
        return "none", ""
    meta = payload.get("approval_meta")
    if row["source"] == "dsh_question" and isinstance(meta, dict):
        # DSH does not attach a free-form read-only flag to approval/request.
        # Trust only its structured tool name, and only an exact allowlist of
        # tools that cannot mutate files or execute commands. Never infer
        # risk from the localized question text or the model's reason.
        tool_name = str(meta.get("tool_name") or "").strip().lower()
        if tool_name in _DSH_READONLY_TOOLS:
            return "read_only", "DSH 只读工具：" + tool_name
        return "unknown", "无法确认 DSH 操作是否只读"
    method = str(payload.get("approval_method") or "")
    if method.endswith("fileChange/requestApproval") or (not method and (payload.get("changes") or payload.get("grantRoot")) and not payload.get("command")):
        return "write", "文件修改请求"
    command = payload.get("command")
    if method.endswith("commandExecution/requestApproval") or command:
        if isinstance(command, list):
            command = " ".join(str(part) for part in command)
        text = str(command or "")
        if is_readonly_command(text):
            return "read_only", "只读命令：" + text[:160]
        return "write", "命令执行：" + (text[:160] or "未知命令")
    return "unknown", "无法确认操作是否只读"


def _submit_auto(row, *, allow, action, risk, reason, policy, detail=""):
    items = routing._public_question(row)["questions"]
    if not items:
        raise ValueError(localize("审批请求缺少问题内容"))
    first = items[0]
    qid = str(first.get("id") or "decision")
    labels = [str(option.get("label")) for option in first.get("options") or [] if isinstance(option, dict)]
    preferred = "允许本次操作" if allow else "拒绝本次操作"
    if preferred not in labels:
        candidates = (("Allow this action", "允许") if allow else ("Decline this action", "拒绝"))
        preferred = next((label for label in candidates if label in labels), "")
        if not preferred:
            raise ApprovalOptionError(localize("审批选项标签无法识别，已转人工确认"))
    answers = {qid: [preferred]}
    reply_id = uuid.uuid4().hex
    routing.submit_question_reply(row["conversation_id"], row["dispatch_id"], row["question_id"], reply_id, answers,
                                  attempt_id=row["attempt_id"] or "", expected_question_revision=row["revision"],
                                  origin="panel", dsh_approval=True)
    _audit(row["conversation_id"], row["dispatch_id"], row["question_id"], policy, risk, action, reason,
           detail or ("label=" + preferred))
    return action


def auto_resolve_approval(conversation, dispatch_id, question_id, attempt_id="", question_row=None):
    """Apply the conversation's approval policy immediately after a question is recorded."""
    try:
        with routing.connection() as db:
            if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 22:
                return None
            row = db.execute("SELECT * FROM questions WHERE dispatch_id=? AND question_id=?",
                             (dispatch_id, question_id)).fetchone()
            if not row or row["kind"] != "approval" or row["state"] != "open":
                return None
            policy = _policy_from_db(db, row["conversation_id"])
        risk, reason = classify_approval_risk(row)
        mode = policy["mode"]
        decision = None
        if mode == "deny_all":
            decision = "auto_deny"
        elif mode == "auto_all":
            decision = "auto_allow"
        elif mode == "auto_readonly" and risk == "read_only":
            decision = "auto_allow"
        if not decision:
            _audit(row["conversation_id"], row["dispatch_id"], row["question_id"], mode, risk, "asked",
                   reason, "等待人工确认")
            return "asked"
        try:
            return _submit_auto(row, allow=(decision == "auto_allow"), action=decision, risk=risk,
                                reason=reason or ("只读自动放行" if decision == "auto_allow" else "策略自动拒绝"), policy=mode)
        except ApprovalOptionError as exc:
            _audit(row["conversation_id"], row["dispatch_id"], row["question_id"], mode, risk, "asked",
                   str(exc), "api 选项标签未匹配允许/拒绝，保留人工确认")
            return "asked"
    except (OSError, ValueError, sqlite3.Error) as exc:
        _audit(conversation, dispatch_id, question_id, "", "", "error", "自动审批失败: " + str(exc)[:200])
        return None


_LAST_TIMEOUT_CHECK = 0.0
_TIMEOUT_LOCK = threading.Lock()


def enforce_approval_timeouts(dispatch_id="", attempt_id=""):
    """Auto-deny open approval questions older than the conversation's timeout policy."""
    global _LAST_TIMEOUT_CHECK
    now = _now()
    with _TIMEOUT_LOCK:
        if now - _LAST_TIMEOUT_CHECK < 900:
            return []
        _LAST_TIMEOUT_CHECK = now
    due = []
    try:
        with routing.connection() as db:
            if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 22:
                return []
            rows = db.execute("""SELECT q.* FROM questions q JOIN jobs j ON j.id=q.dispatch_id AND j.attempt_id=q.attempt_id
                WHERE q.kind='approval' AND q.state='open' AND j.status='running'
                  AND (?='' OR q.dispatch_id=?) AND (?='' OR q.attempt_id=?)""",
                              (dispatch_id, dispatch_id, attempt_id, attempt_id)).fetchall()
            for row in rows:
                policy = _policy_from_db(db, row["conversation_id"])
                if (policy["timeout_s"] > 0 and policy["timeout_action"] == "deny"
                        and now - row["created_ms"] >= policy["timeout_s"] * 1000):
                    due.append((row, policy))
    except (OSError, sqlite3.Error):
        return []
    actions = []
    for row, policy in due:
        try:
            risk, reason = classify_approval_risk(row)
            _submit_auto(row, allow=False, action="timeout_deny", risk=risk,
                         reason=f"审批超时 {policy['timeout_s']} 秒未确认，按策略自动拒绝",
                         policy=policy["mode"], detail="timeout")
            actions.append(row["question_id"])
        except (OSError, ValueError, sqlite3.Error):
            pass
    return actions


# ---------------------------------------------------------------------------
# Safe auto-retry / dead-letter
# ---------------------------------------------------------------------------
RETRYABLE_KINDS = ("capacity", "rate_limit", "network", "active_writer", "resource_conflict")
RETRY_BASE_SECONDS = max(1.0, float(os.environ.get("ANTIGRAVITY_MONITOR_RETRY_BASE_SECONDS", "30")))
RETRY_MAX_SECONDS = max(RETRY_BASE_SECONDS, float(os.environ.get("ANTIGRAVITY_MONITOR_RETRY_MAX_SECONDS", "600")))
RETRY_TICK_SECONDS = max(1.0, float(os.environ.get("ANTIGRAVITY_MONITOR_RETRY_TICK_SECONDS", "5")))


def backoff_ms(attempts):
    exponent = max(0, min(10, int(attempts or 0) - 1))
    delay = min(RETRY_MAX_SECONDS, RETRY_BASE_SECONDS * (2 ** exponent))
    return int(delay * 1000)


def classify_failure(trace, job_row):
    events = trace.get("events") or []
    parts = []
    for key in ("error", "last_error", "failure_reason"):
        if trace.get(key):
            parts.append(str(trace[key]))
    for event in events:
        if event.get("kind") == "commentary" and event.get("text"):
            parts.append(str(event["text"]))
    blob = "\n".join(parts)
    low = blob.casefold()
    if re.search(r"already has an active writer|already owned by an active write handle|active writer", low):
        kind = "active_writer"
    elif re.search(r"resource conflict|资源冲突|resource_conflict", low):
        kind = "resource_conflict"
    elif re.search(r"rate limit|rate_limit|\b429\b|too many requests|usage limit|hit your limit|额度", low):
        kind = "rate_limit"
    elif re.search(r"capacity|at capacity|overloaded|server is overloaded|service unavailable|\b503\b|capacity_exceeded", low):
        kind = "capacity"
    elif re.search(r"timed? ?out|timeout|connection reset|econnreset|etimedout|enotfound|network|fetch failed|socket|getaddrinfo|dns|unexpected eof|broken pipe|connection closed", low):
        kind = "network"
    else:
        kind = "other"
    stage = trace.get("failure_stage") or ("" if trace.get("workdir") else "prelaunch")
    if not stage:
        stage = "run"
    tool_events = [event for event in events
                   if event.get("kind") in ("command", "file_change") or event.get("cmd") or event.get("changes")]
    has_files = bool(trace.get("files") or trace.get("pending_files"))
    side_effects = job_row["mode"] == "write" and (bool(tool_events) or has_files)
    prelaunch = stage in ("prelaunch", "workspace", "launch", "setup")
    retryable = (not side_effects) and (prelaunch or kind in RETRYABLE_KINDS)
    detail = next((part.strip() for part in reversed(parts) if part.strip()), "")[:500]
    return {"kind": kind, "stage": stage, "retryable": retryable, "detail": detail,
            "side_effects": side_effects, "tool_events": len(tool_events)}


def analyze_failed_job(db, row, now):
    trace = routing.job_trace(db, row)
    info = classify_failure(trace, row)
    attempts = row["attempt_count"] or 0
    max_attempts = row["max_attempts"] or 3
    if info["retryable"] and attempts < max_attempts:
        delay = backoff_ms(attempts)
        db.execute("""UPDATE jobs SET last_error_kind=?, last_error=?, failure_stage=?, next_retry_ms=?,
                      retry_state='scheduled', dead_letter=0, dead_letter_at=NULL
                      WHERE id=? AND status='failed' AND retry_state=''""",
                   (info["kind"], info["detail"], info["stage"], now + delay, row["id"]))
        return "scheduled"
    db.execute("""UPDATE jobs SET last_error_kind=?, last_error=?, failure_stage=?, next_retry_ms=NULL,
                  retry_state='dead_letter', dead_letter=1, dead_letter_at=?
                  WHERE id=? AND status='failed' AND retry_state=''""",
               (info["kind"], info["detail"], info["stage"], now, row["id"]))
    return "dead_letter"


def _relaunch_job(job_id, *, manual=False, now=None):
    now = now or _now()
    try:
        with routing.connection(True) as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                return {"ok": False, "error": localize("找不到该派单")}
            if row["status"] == "running":
                return {"ok": False, "error": localize("该任务正在运行，无需重试")}
            if row["status"] != "failed":
                return {"ok": False, "error": localize("只有失败的派单可以重试")}
            if not manual and (row["retry_state"] != "scheduled" or (row["next_retry_ms"] or 0) > now):
                return {"ok": False, "skipped": True}
            db.execute("""UPDATE jobs SET retry_state='retrying', next_retry_ms=NULL, dead_letter=0,
                          dead_letter_at=NULL, schedule_failures=0 WHERE id=?""", (job_id,))
            routing.start_job(db, job_id, row["executor"], retry=True)
            return {"ok": True, "dispatch_id": job_id}
    except Exception as exc:  # noqa: BLE001 - failure must reschedule/dead-letter, never crash the scheduler
        try:
            with routing.connection(True) as db:
                row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
                if row and row["status"] == "failed":
                    failures = (row["schedule_failures"] or 0) + 1
                    attempts = row["attempt_count"] or 0
                    max_attempts = row["max_attempts"] or 3
                    if failures >= 3 or attempts >= max_attempts:
                        db.execute("""UPDATE jobs SET retry_state='dead_letter', dead_letter=1, dead_letter_at=?,
                                      next_retry_ms=NULL, schedule_failures=?,
                                      last_error_kind=coalesce(nullif(last_error_kind,''),'launch'), last_error=?
                                      WHERE id=?""", (now, failures, str(exc)[:500], job_id))
                    else:
                        db.execute("""UPDATE jobs SET retry_state='scheduled', next_retry_ms=?, schedule_failures=?,
                                      last_error_kind=coalesce(nullif(last_error_kind,''),'launch'), last_error=?
                                      WHERE id=?""", (now + backoff_ms(max(1, attempts)), failures, str(exc)[:500], job_id))
        except (OSError, sqlite3.Error):
            pass
        return {"ok": False, "error": str(exc)}


def manual_retry(conversation, dispatch_id):
    conversation = routing.identity(conversation)
    dispatch_id = routing.identity(dispatch_id)
    with routing.connection(True) as db:
        row = db.execute("SELECT * FROM jobs WHERE id=? AND conversation=?", (dispatch_id, conversation)).fetchone()
        if not row:
            raise ValueError(localize("当前对话找不到该派单"))
        if row["status"] == "running":
            raise ValueError(localize("该任务正在运行，无需重试"))
        if row["status"] != "failed":
            raise ValueError(localize("只有失败的派单可以重试"))
        attempts = row["attempt_count"] or 0
        if attempts >= (row["max_attempts"] or 3):
            db.execute("UPDATE jobs SET max_attempts=? WHERE id=?", (attempts + 1, dispatch_id))
    result = _relaunch_job(dispatch_id, manual=True, now=_now())
    if not result.get("ok"):
        raise ValueError(result.get("error") or localize("重试启动失败"))
    return result


def abandon_job(conversation, dispatch_id):
    conversation = routing.identity(conversation)
    dispatch_id = routing.identity(dispatch_id)
    with routing.connection(True) as db:
        row = db.execute("SELECT * FROM jobs WHERE id=? AND conversation=?", (dispatch_id, conversation)).fetchone()
        if not row:
            raise ValueError(localize("当前对话找不到该派单"))
        if row["status"] == "running":
            raise ValueError(localize("该任务正在运行，请先中止后再放弃"))
        db.execute("""UPDATE jobs SET retry_state='abandoned', dead_letter=1, dead_letter_at=?, next_retry_ms=NULL
                      WHERE id=?""", (_now(), dispatch_id))
    return {"ok": True, "dispatch_id": dispatch_id, "abandoned": True}


def list_retry_jobs(conversation=""):
    expire_leases()
    now = _now()
    summary = {"scheduled": 0, "dead_letter": 0, "total": 0}
    try:
        with routing.connection() as db:
            if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 22:
                return {"jobs": [], "summary": summary, "checked_at": now, "base_seconds": RETRY_BASE_SECONDS}
            where = "status='failed' AND retry_state IN ('scheduled','dead_letter','retrying')"
            params = []
            if conversation:
                where += " AND conversation=?"
                params.append(conversation)
            rows = db.execute(f"""SELECT id,conversation,executor,mode,attempt_count,max_attempts,next_retry_ms,
                    last_error_kind,last_error,failure_stage,retry_state,dead_letter,dead_letter_at,updated,substr(prompt,1,200) AS prompt
                FROM jobs WHERE {where}
                ORDER BY CASE retry_state WHEN 'dead_letter' THEN 0 ELSE 1 END, coalesce(next_retry_ms, dead_letter_at, updated) DESC
                LIMIT 100""", params).fetchall()
    except (OSError, sqlite3.Error):
        return {"jobs": [], "summary": summary, "checked_at": now, "base_seconds": RETRY_BASE_SECONDS}
    jobs = []
    for row in rows:
        item = dict(row)
        item["next_retry_in_ms"] = max(0, (item["next_retry_ms"] or 0) - now) if item["next_retry_ms"] else None
        jobs.append(item)
        if item["retry_state"] == "dead_letter":
            summary["dead_letter"] += 1
        else:
            summary["scheduled"] += 1
    summary["total"] = len(jobs)
    return {"jobs": jobs, "summary": summary, "checked_at": now, "base_seconds": RETRY_BASE_SECONDS}


def process_retry_tick(now=None, *, launch=True):
    now = int(now if now is not None else _now())
    summary = {"analyzed": 0, "scheduled": 0, "dead_letter": 0, "launched": 0, "failed_launch": 0, "paused": 0}
    # One owner across dashboard and every MCP process. A skipped tick is safe:
    # the owner is already doing the same work and the next tick is 5s away.
    import dispatch_log

    lock_path = routing.codex_home() / "monitor-retry-scheduler.lock"
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with dispatch_log.locked(lock_path, wait=False):
            return _process_retry_tick_locked(now, launch=launch, summary=summary)
    except OSError:
        return summary


def _process_retry_tick_locked(now, *, launch=True, summary=None):
    summary = summary or {"analyzed": 0, "scheduled": 0, "dead_letter": 0, "launched": 0, "failed_launch": 0, "paused": 0}
    due = []
    # Read-only preflight: an idle Monitor must not open BEGIN IMMEDIATE every tick.
    try:
        with routing.connection() as db:
            if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 22:
                return summary
            pending_analysis = db.execute(
                "SELECT 1 FROM jobs WHERE status='failed' AND retry_state='' LIMIT 1").fetchone() is not None
            if not pending_analysis:
                due = [dict(row) for row in db.execute("""SELECT id,executor,conversation FROM jobs
                    WHERE status='failed' AND retry_state='scheduled' AND next_retry_ms IS NOT NULL AND next_retry_ms<=?
                    ORDER BY next_retry_ms LIMIT 10""", (now,)).fetchall()]
    except (OSError, sqlite3.Error):
        return summary
    if pending_analysis:
        try:
            with routing.connection(True) as db:
                rows = db.execute("SELECT * FROM jobs WHERE status='failed' AND retry_state='' LIMIT 100").fetchall()
                for row in rows:
                    result = analyze_failed_job(db, row, now)
                    summary["analyzed"] += 1
                    summary["scheduled" if result == "scheduled" else "dead_letter"] += 1
                due = [dict(row) for row in db.execute("""SELECT id,executor,conversation FROM jobs
                    WHERE status='failed' AND retry_state='scheduled' AND next_retry_ms IS NOT NULL AND next_retry_ms<=?
                    ORDER BY next_retry_ms LIMIT 10""", (now,)).fetchall()]
        except (OSError, sqlite3.Error):
            return summary
    if launch:
        try:
            import account_bridge
            switching = bool(account_bridge.switch_plan_active())
        except Exception:
            switching = False
        try:
            import dispatch_gate
            gate_enabled = dispatch_gate.is_enabled
        except Exception:
            gate_enabled = lambda _conversation: False
        for row in due:
            if not gate_enabled(row.get("conversation") or ""):
                # The conversation's dispatch gate is closed: keep the retry
                # scheduled without launching a new attempt.
                summary["paused"] += 1
                continue
            if switching and row.get("executor") == "codex":
                # Half-automatic account switch: keep Codex retries scheduled
                # while the current account is planned for switching.  The
                # next tick after a switch (or quota recovery) launches them.
                summary["paused"] += 1
                continue
            result = _relaunch_job(row["id"], manual=False, now=now)
            if result.get("ok"):
                summary["launched"] += 1
            elif not result.get("skipped"):
                summary["failed_launch"] += 1
    try:
        enforce_approval_timeouts()
    except Exception:
        pass
    expire_leases()
    return summary


_RETRY_THREAD = None
_RETRY_LOCK = threading.Lock()


def start_retry_scheduler():
    global _RETRY_THREAD
    with _RETRY_LOCK:
        if _RETRY_THREAD and _RETRY_THREAD.is_alive():
            return _RETRY_THREAD

        def _loop():
            while True:
                try:
                    process_retry_tick()
                except Exception:  # noqa: BLE001 - scheduler must stay alive
                    pass
                time.sleep(RETRY_TICK_SECONDS)

        _RETRY_THREAD = threading.Thread(target=_loop, name="monitor-retry-scheduler", daemon=True)
        _RETRY_THREAD.start()
        return _RETRY_THREAD
