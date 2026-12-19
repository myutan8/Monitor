"""Per-conversation hard gate for creating new Monitor dispatches.

Default: closed.  The local Monitor panel (app-only MCP tool or the same-origin
HTTP dashboard API) can arm one conversation explicitly.  The routing entry
points check this gate before creating a dispatch, switching the executor or
starting a new continuation round.  Existing jobs, viewing, approvals, steering
and cancellation are not blocked by the gate.

State is deliberately kept outside the SQLite ledger: a tiny JSON file in
CODEX_HOME avoids a schema migration and has no effect on task data.  Missing,
unreadable or malformed files fail closed (disabled).
"""
from __future__ import annotations

import json
import os
import threading
import time

from monitor_language import localize


class DispatchGateClosed(ValueError):
    code = "dispatch_gate_closed"

    def __init__(self, conversation: str = ""):
        super().__init__(localize(
            "当前对话未开启 Monitor 派单：请先在 Monitor 面板点击「派单」开关开启后再试；"
            "开启后仍需你明确要求才会派单。"
        ))
        self.conversation = conversation


def gate_path():
    import routing

    return routing.codex_home() / "monitor-dispatch-gates.json"


def _empty():
    return {"version": 1, "conversations": {}}


def _load(path):
    try:
        with open(path, encoding="utf-8") as stream:
            document = json.load(stream)
    except (OSError, ValueError):
        return _empty()
    if not isinstance(document, dict) or not isinstance(document.get("conversations"), dict):
        return _empty()
    return document


def _save(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".tmp.{os.getpid()}.{threading.get_ident()}")
    temporary.write_text(json.dumps(document, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, path)


def is_enabled(conversation):
    import routing

    if not routing.is_identity(conversation):
        return False
    entry = _load(gate_path())["conversations"].get(conversation)
    return isinstance(entry, dict) and entry.get("enabled") is True


def require_enabled(conversation):
    import routing

    routing.identity(conversation)
    if not is_enabled(conversation):
        raise DispatchGateClosed(conversation)


def snapshot(conversation=""):
    enabled = bool(conversation and is_enabled(conversation))
    return {"conversation_id": conversation or "", "dispatch_enabled": enabled}


def set_enabled(conversation, enabled):
    """Arm or disarm one conversation and return its new snapshot.

    Writes are serialized with a local file lock and atomic replacement so
    concurrent panel clicks / MCP processes cannot corrupt the document.
    """
    import routing
    import dispatch_log

    conversation = routing.identity(conversation)
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be a boolean")
    path = gate_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with dispatch_log.locked(path.with_suffix(".lock"), wait=True, timeout=10):
        document = _load(path)
        conversations = document["conversations"]
        now = int(time.time() * 1000)
        if enabled:
            entry = conversations.get(conversation)
            if not isinstance(entry, dict):
                entry = {}
            entry["enabled"] = True
            entry["updated_ms"] = now
            conversations[conversation] = entry
        else:
            conversations.pop(conversation, None)
        document["version"] = 1
        _save(path, document)
    return {"conversation_id": conversation, "dispatch_enabled": enabled, "updated_ms": now}
