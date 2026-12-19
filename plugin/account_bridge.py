"""Half-automatic Codex account-switch awareness for Monitor.

CodexPanel owns account credentials and switching decisions.  Monitor only
reads CodexPanel's local state files (never writes auth.json) to:
  * use the current account's cached quota when it is fresher than Monitor's rollout quota;
  * detect that a switch happened (switch_log or auth account_id change);
  * plan a switch when the current account's 5h remaining quota <= threshold;
  * pause automatic Codex retries while a switch is planned, then resume after a switch.
"""
from datetime import datetime
import copy
import json
import math
import os
import pathlib
import time

import dispatch_log
import routing

THRESHOLD_PERCENT = float(os.environ.get("ANTIGRAVITY_MONITOR_SWITCH_THRESHOLD", "6"))
RELEASE_PERCENT = max(THRESHOLD_PERCENT, float(os.environ.get("ANTIGRAVITY_MONITOR_SWITCH_RELEASE", "10")))
_LAST_PLAN_CHECK = {"at": 0.0, "value": False}


def state_path():
    return routing.codex_home() / "monitor-account-switch.json"


def panel_home():
    raw = os.environ.get("CODEXPANEL_DATA_DIR", "").strip()
    if raw:
        return pathlib.Path(raw)
    local = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME") or str(pathlib.Path.home() / ".local" / "share")
    return pathlib.Path(local) / "CodexPanel"


def _read_json(path, limit=2_000_000):
    try:
        with open(path, encoding="utf-8") as stream:
            raw = stream.read(limit)
        return json.loads(raw)
    except (OSError, ValueError):
        return None


def _number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def _parse_local_ms(text):
    if not isinstance(text, str) or not text.strip():
        return None
    for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return int(datetime.strptime(text.strip(), pattern).timestamp() * 1000)
        except ValueError:
            pass
    return None


_AUTH_CACHE = {"key": None, "value": None}


def _read_auth():
    path = routing.codex_home() / "auth.json"
    try:
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size, st.st_ctime_ns)
    except OSError:
        key = (str(path), None, None, None)
    if _AUTH_CACHE.get("key") == key and _AUTH_CACHE.get("value") is not None:
        return dict(_AUTH_CACHE["value"])
    document = _read_json(path)
    if not isinstance(document, dict):
        value = {"available": False, "account_id": "", "email": "", "plan": "", "mtime_ms": 0}
        _AUTH_CACHE.update(key=key, value=value)
        return dict(value)
    tokens = document.get("tokens") if isinstance(document.get("tokens"), dict) else {}
    mtime_ms = int(st.st_mtime * 1000) if key[1] is not None else 0
    value = {
        "available": True,
        "account_id": str(tokens.get("account_id") or ""),
        "email": str(document.get("email") or ""),
        "plan": str(document.get("plan") or document.get("plan_type") or ""),
        "mtime_ms": mtime_ms,
    }
    _AUTH_CACHE.update(key=key, value=value)
    return dict(value)


_PANEL_CACHE = {"key": None, "value": None}


def _panel_key(panel):
    stamps = []
    for name in ("meta.json", "switch_log.json", "settings.json"):
        try:
            st = (panel / name).stat()
            stamps.append((st.st_mtime_ns, st.st_size, st.st_ctime_ns))
        except OSError:
            stamps.append(None)
    return str(panel), tuple(stamps)


def _read_panel():
    base = panel_home()
    panel = base / "panel"
    key = _panel_key(panel)
    if _PANEL_CACHE.get("key") == key and _PANEL_CACHE.get("value") is not None:
        return _PANEL_CACHE["value"]
    meta = _read_json(panel / "meta.json")
    accounts = meta.get("accounts") if isinstance(meta, dict) and isinstance(meta.get("accounts"), dict) else {}
    switch_log = _read_json(panel / "switch_log.json")
    if not isinstance(switch_log, list):
        switch_log = []
    latest = switch_log[-1] if switch_log and isinstance(switch_log[-1], dict) else None
    settings = _read_json(panel / "settings.json")
    value = {
        "available": (panel / "meta.json").is_file() or (panel / "switch_log.json").is_file(),
        "accounts": accounts,
        "switch_log": switch_log,
        "latest_switch": latest,
        "settings": settings if isinstance(settings, dict) else {},
    }
    _PANEL_CACHE.update(key=key, value=value)
    return value


def _account_meta(panel, auth):
    accounts = panel.get("accounts") or {}
    account_id = auth.get("account_id") or ""
    entry = accounts.get(account_id) if account_id else None
    return entry if isinstance(entry, dict) else {}


def _panel_quota(panel, auth, base_quota=None):
    entry = _account_meta(panel, auth)
    used_5h = _number(entry.get("cached_5h_used"))
    used_week = _number(entry.get("cached_week_used"))
    updated_ms = _parse_local_ms(entry.get("cached_quota_at"))
    if used_5h is None and used_week is None:
        return None

    def window(used, resets_text, minutes):
        if used is None:
            return None
        used = max(0.0, min(100.0, used))
        return {
            "used_percent": round(used, 1),
            "remaining_percent": round(100.0 - used, 1),
            "window_minutes": minutes,
            "resets_at_ms": _parse_local_ms(resets_text),
        }

    result = {
        "limit_id": (base_quota or {}).get("limit_id", "codex") if isinstance(base_quota, dict) else "codex",
        "plan_type": (base_quota or {}).get("plan_type") if isinstance(base_quota, dict) else None,
        "updated_ms": updated_ms or 0,
        "source": "codexpanel",
    }
    primary = window(used_5h, entry.get("cached_5h_resets_at"), 300)
    secondary = window(used_week, entry.get("cached_week_resets_at"), 10080)
    if primary:
        result["primary"] = primary
    if secondary:
        result["secondary"] = secondary
    return result if (primary or secondary) else None


def _remaining_5h(quota):
    if not isinstance(quota, dict):
        return None
    primary = quota.get("primary")
    if isinstance(primary, dict):
        remaining = _number(primary.get("remaining_percent"))
        if remaining is not None:
            return remaining
    return None


def _merge(monitor_quota, state, panel, auth):
    panel_quota = _panel_quota(panel, auth, monitor_quota)
    switch_at = int(state.get("last_switch_at_ms") or 0)
    monitor_valid = bool(isinstance(monitor_quota, dict) and monitor_quota.get("primary")
                         and (not switch_at or int(monitor_quota.get("updated_ms") or 0) >= switch_at))
    if panel_quota and monitor_valid:
        monitor_updated = int(monitor_quota.get("updated_ms") or 0)
        panel_updated = int(panel_quota.get("updated_ms") or 0)
        merged = dict(monitor_quota)
        merged["source"] = "monitor"
        source = "monitor"
        for key in ("primary", "secondary"):
            candidate = panel_quota.get(key)
            current = monitor_quota.get(key)
            if candidate and (not current or panel_updated >= monitor_updated):
                merged[key] = candidate
                source = "codexpanel"
        if source == "codexpanel":
            merged["updated_ms"] = max(panel_updated, monitor_updated)
            merged["source"] = "codexpanel"
    elif panel_quota:
        merged, source = dict(panel_quota), "codexpanel"
    elif monitor_valid:
        merged, source = dict(monitor_quota), "monitor"
        merged["source"] = source
    else:
        merged, source = None, ""
    return merged, _account_meta(panel, auth), source, panel_quota


def _default_state():
    return {
        "version": 1,
        "threshold_percent": THRESHOLD_PERCENT,
        "release_percent": RELEASE_PERCENT,
        "plan_active": False,
        "plan_at_ms": None,
        "plan_remaining_percent": None,
        "plan_account_id": "",
        "last_account_id": "",
        "last_email": "",
        "last_switch_ts": "",
        "last_switch_to_id": "",
        "last_switch_at_ms": 0,
        "last_switch_detected_ms": 0,
        "switch_seq": 0,
        "resumed_at_ms": 0,
        "updated_ms": 0,
    }


_STATE_CACHE = {"key": None, "document": None}


def _state_key(path):
    try:
        st = path.stat()
        return str(path), st.st_mtime_ns, st.st_size, st.st_ctime_ns
    except OSError:
        return str(path), None, None, None


def _load_state():
    path = state_path()
    key = _state_key(path)
    if _STATE_CACHE.get("key") == key and _STATE_CACHE.get("value_ready") is True:
        document = _STATE_CACHE.get("document")
    else:
        document = _read_json(path)
        _STATE_CACHE.update(key=key, document=document, value_ready=True)
    state = _default_state()
    if isinstance(document, dict):
        state.update(copy.deepcopy(document))
    return state


def _save_state(state):
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".tmp.{os.getpid()}")
    temporary.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, path)
    _STATE_CACHE.update(key=None, document=None, value_ready=False)


def _apply_evaluation(state, auth, panel, monitor_quota, now):
    changed = False
    latest = panel.get("latest_switch") or {}
    latest_ts = str(latest.get("ts") or "")
    latest_to = str(latest.get("to_id") or "")
    current_id = auth.get("account_id") or auth.get("email") or ""
    if not state.get("last_account_id") and current_id:
        state["last_account_id"] = current_id
        state["last_email"] = auth.get("email") or ""
        if latest and not state.get("last_switch_ts"):
            state["last_switch_ts"] = latest_ts
            state["last_switch_to_id"] = latest_to
        changed = True
    else:
        switched = bool(current_id and state.get("last_account_id") and current_id != state.get("last_account_id"))
        if latest and latest_ts and state.get("last_switch_ts") and latest_ts != state.get("last_switch_ts"):
            switched = True
        if switched:
            state["last_switch_at_ms"] = now
            state["last_switch_detected_ms"] = now
            # CodexPanel updates auth.json and switch_log.json in separate writes.
            # Collapse both observations into one logical switch event.
            recent_switch = now - int(state.get("previous_switch_at_ms") or 0) < 15000
            if not recent_switch:
                state["switch_seq"] = int(state.get("switch_seq") or 0) + 1
            state["previous_switch_at_ms"] = now
            state["plan_active"] = False
            state["plan_at_ms"] = None
            state["plan_remaining_percent"] = None
            state["resumed_at_ms"] = now
            if latest_ts:
                state["last_switch_ts"] = latest_ts
            if latest_to or current_id:
                state["last_switch_to_id"] = latest_to or current_id
            changed = True
        if current_id and current_id != state.get("last_account_id"):
            state["last_account_id"] = current_id
            changed = True
        if auth.get("email") and auth.get("email") != state.get("last_email"):
            state["last_email"] = auth.get("email")
            changed = True
        if latest_ts and latest_ts != state.get("last_switch_ts") and state.get("last_switch_ts"):
            state["last_switch_ts"] = latest_ts
            changed = True
        if latest_to and latest_to != state.get("last_switch_to_id"):
            state["last_switch_to_id"] = latest_to
            changed = True
    if current_id and state.get("last_switch_to_id") is None:
        state["last_switch_to_id"] = current_id
    merged, entry, source, panel_quota = _merge(monitor_quota, state, panel, auth)
    remaining = _remaining_5h(merged)
    threshold = THRESHOLD_PERCENT
    release = max(RELEASE_PERCENT, threshold)
    if state.get("threshold_percent") != threshold or state.get("release_percent") != release:
        state["threshold_percent"] = threshold
        state["release_percent"] = release
        changed = True
    if remaining is not None:
        if not state.get("plan_active") and remaining <= threshold:
            state["plan_active"] = True
            state["plan_at_ms"] = now
            state["plan_remaining_percent"] = round(remaining, 1)
            state["plan_account_id"] = current_id
            changed = True
        elif state.get("plan_active") and remaining > release:
            state["plan_active"] = False
            state["plan_at_ms"] = None
            state["plan_remaining_percent"] = None
            state["resumed_at_ms"] = now
            changed = True
        elif state.get("plan_active") and state.get("plan_remaining_percent") != round(remaining, 1):
            state["plan_remaining_percent"] = round(remaining, 1)
            changed = True
    return state, changed, merged, entry, source, panel_quota, remaining


def _snapshot(state, auth, panel, entry, source, panel_quota, remaining, merged):
    label = str(entry.get("tag") or entry.get("note") or auth.get("email") or auth.get("account_id") or "")
    return {
        "plan_active": bool(state.get("plan_active")),
        "plan_at_ms": state.get("plan_at_ms"),
        "remaining_percent": round(remaining, 1) if remaining is not None else None,
        "threshold_percent": THRESHOLD_PERCENT,
        "release_percent": max(RELEASE_PERCENT, THRESHOLD_PERCENT),
        "quota_source": source,
        "quota": merged,
        "account": {
            "account_id": auth.get("account_id") or "",
            "email": auth.get("email") or "",
            "label": label,
            "tag": str(entry.get("tag") or ""),
            "plan": str(entry.get("plan") or auth.get("plan") or ""),
        },
        "panel_available": bool(panel.get("available")),
        "panel_quota_updated_ms": panel_quota.get("updated_ms") if panel_quota else None,
        "last_switch": {
            "ts": state.get("last_switch_ts") or "",
            "to_id": state.get("last_switch_to_id") or "",
            "detected_at_ms": int(state.get("last_switch_detected_ms") or 0),
        },
        "switch_seq": int(state.get("switch_seq") or 0),
        "switched_at_ms": int(state.get("last_switch_at_ms") or 0),
        "resumed_at_ms": int(state.get("resumed_at_ms") or 0),
        "updated_ms": int(state.get("updated_ms") or time.time() * 1000),
    }


def evaluate(monitor_quota=None, *, now_ms=None):
    """Update and return (merged_quota, account_switch_snapshot).

    Snapshot state writes are single-flighted with a local file lock so the
    dashboard and MCP servers do not double-increment switch_seq.
    """
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    auth = _read_auth()
    panel = _read_panel()
    try:
        with dispatch_log.locked(state_path().with_suffix(".lock"), wait=False):
            state = _load_state()
            state, changed, merged, entry, source, panel_quota, remaining = _apply_evaluation(
                state, auth, panel, monitor_quota, now)
            if changed:
                state["updated_ms"] = now
                _save_state(state)
    except OSError:
        state = _load_state()
        state, _changed, merged, entry, source, panel_quota, remaining = _apply_evaluation(
            state, auth, panel, monitor_quota, now)
    return merged, _snapshot(state, auth, panel, entry, source, panel_quota, remaining, merged)


def snapshot():
    try:
        import dashboard_server
        quota = dashboard_server.latest_codex_quota()
    except Exception:
        quota = None
    _merged, summary = evaluate(quota)
    return summary


def switch_plan_active():
    """Cheap (1s cached) check used by the retry scheduler."""
    now = time.monotonic()
    if now - _LAST_PLAN_CHECK["at"] < 1.0:
        return bool(_LAST_PLAN_CHECK["value"])
    try:
        import dashboard_server
        quota = dashboard_server.latest_codex_quota()
    except Exception:
        quota = None
    _merged, summary = evaluate(quota)
    _LAST_PLAN_CHECK.update(at=now, value=bool(summary.get("plan_active")))
    return _LAST_PLAN_CHECK["value"]


def fingerprint_parts():
    base = panel_home() / "panel"
    paths = (routing.codex_home() / "auth.json", base / "meta.json", base / "switch_log.json")
    parts = []
    for path in paths:
        try:
            stat = path.stat()
            parts.append(f"acct:{path.name}:{stat.st_mtime_ns}:{stat.st_size}")
        except OSError:
            parts.append(f"acct:{path.name}:0:0")
    return tuple(parts)
