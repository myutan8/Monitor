"""Hand a message to the native Codex thread's queue. Its current writer runs the turn."""
import asyncio
from contextlib import closing
import hashlib
import os
import sqlite3
import time
import uuid

from codex_paths import codex_home
import executables
import model_catalog
from monitor_language import localize


def receipt_path():
    return codex_home() / "monitor-codex-queue-receipts.sqlite3"


def _client_id(thread, request_id):
    return str(uuid.uuid5(uuid.UUID(thread), "codex-monitor:" + request_id))


def _has_delivery_rows(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='delivery'").fetchone() is not None


def delivery_revision(conversation):
    path = receipt_path()
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if _has_delivery_rows(db):
            return db.execute("""SELECT max(d.rowid), count(s.native_id), sum(d.revision)
                FROM delivery d LEFT JOIN submitted s USING(request_id) WHERE conversation=?""", (conversation,)).fetchone()


def delivery_history(thread, conversation, turns):
    """Match native user-message IDs and keep the last observed turn state across restarts."""
    path = receipt_path()
    if not conversation or not path.is_file():
        return []
    # This function only reads receipts/turns; opening rw can create WAL/lock
    # contention in the state hot path, especially during read-only verification.
    mode = "ro"
    with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=4)) as db:
        db.row_factory = sqlite3.Row
        if not _has_delivery_rows(db):
            return []
        rows = db.execute("""SELECT d.*, s.native_id FROM delivery d LEFT JOIN submitted s USING(request_id)
            WHERE thread=? AND conversation=? ORDER BY d.rowid DESC""", (thread, conversation)).fetchall()
        if not rows:
            return []
        observed = {cid: t for t in turns for cid in t.get("native_user_client_ids", ())}
        by_turn = {t["turn_id"]: t for t in turns}
        receipts = []
        for row in rows:
            progress = row["progress"]
            turn = observed.get(row["client_id"]) or by_turn.get(row["turn_id"])
            if turn and progress not in ("completed", "failed", "aborted"):
                status = turn.get("native_delivery_result") or "started"
                if progress != status or not row["turn_id"]:
                    if read_only:
                        progress = status
                    else:
                        with db:
                            db.execute("""UPDATE delivery SET progress=?, turn_id=?, revision=revision+1
                                WHERE request_id=? AND progress=?""",
                                (status, turn["turn_id"], row["request_id"], progress))
                            progress = db.execute("SELECT progress FROM delivery WHERE request_id=?",
                                                  (row["request_id"],)).fetchone()[0]
            if progress == "submitted":
                progress = "queued" if row["native_id"] else "unconfirmed"
            receipts.append({"request_id": row["request_id"], "preview": row["preview"], "status": progress,
                             "created_ms": row["created_ms"]})
        return receipts


def _receipt(row, fingerprint):
    if row["digest"] != fingerprint:
        raise ValueError(localize("这条消息编号已用于其他内容，请刷新后重试。"))
    if row["native_id"]:
        return {"id": row["native_id"], "replayed": True}
    return None


async def _find_submission(request, thread, client_id):
    # An acknowledgement can be lost on either side of the native queue's drain.
    # An inconclusive read must never cause a second queue/add.
    for method, params in (
        ("thread/queue/list", {"limit": 50}),
        ("thread/turns/list", {"limit": 5, "itemsView": "full"}),
    ):
        cursor = None
        for page in range(4):
            result = await request(page + 10, method, {"threadId": thread, "cursor": cursor, **params})
            for entry in result["data"]:
                if method == "thread/queue/list":
                    if entry.get("clientUserMessageId") == client_id:
                        return entry["id"]
                else:
                    for item in entry.get("items", []):
                        if item.get("type") == "userMessage" and item.get("clientId") == client_id:
                            return item["id"]
            cursor = result.get("nextCursor")
            if not cursor:
                break
    return None


async def _submit(db, thread, request_id, message, digest):
    cli = executables.executable("codex")
    if not cli:
        raise ValueError(localize("找不到 Codex 启动程序"))
    command = executables.codex_command(cli)
    # queue/add echoes its text, including JSON escapes. MCP also accepts long, multiline replies.
    async with model_catalog.native_requests(command, codex_home(), experimental=True,
                                             response_limit=16 * 1024 * 1024) as request:
        # A request ID may originate from an older panel and need not itself be a UUID.
        client_id = _client_id(thread, request_id)
        with db:
            inserted = db.execute("INSERT OR IGNORE INTO submitted(request_id, digest) VALUES (?, ?)",
                                  (request_id, digest)).rowcount
        if inserted:
            payload = {"threadId": thread, "clientUserMessageId": client_id,
                       "input": [{"type": "text", "text": message, "text_elements": []}]}
            try:
                result = await request(2, "thread/queue/add", payload)
            except model_catalog.NativeRequestRejected as exc:
                # Invalid method/params preclude acceptance. Internal errors can follow a commit.
                if exc.code in (-32601, -32602):
                    with db:
                        db.execute("DELETE FROM submitted WHERE request_id=? AND native_id IS NULL", (request_id,))
                        if _has_delivery_rows(db):
                            db.execute("UPDATE delivery SET progress='rejected', revision=revision+1 WHERE request_id=?",
                                       (request_id,))
                raise
            queued = result.get("queuedSubmission") or {}
            native_id = queued.get("id") if queued.get("clientUserMessageId") == client_id else None
        else:
            row = db.execute("SELECT * FROM submitted WHERE request_id=?", (request_id,)).fetchone()
            if row is None:
                raise ValueError(localize("队列请求尚未确认，请用原消息重试。"))
            receipt = _receipt(row, digest)
            if receipt:
                return receipt
            native_id = await _find_submission(request, thread, client_id)
        if not native_id:
            raise ValueError(localize("队列请求尚未确认，请用原消息重试。"))
        with db:
            db.execute("UPDATE submitted SET native_id=? WHERE request_id=?", (native_id, request_id))
            if _has_delivery_rows(db):
                db.execute("UPDATE delivery SET progress='submitted', revision=revision+1 WHERE request_id=? AND progress='rejected'",
                           (request_id,))
        return {"id": native_id, "replayed": not inserted}


def enqueue(session_id, request_id, text, *, conversation=""):
    """Caller has verified the exact Monitor dispatch, conversation and native thread."""
    thread = str(uuid.UUID(session_id))
    digest = hashlib.sha256((thread + "\0" + text).encode("utf-8")).hexdigest()
    # Only Monitor receipts live here. Codex owns its own conversation and queue storage.
    with closing(sqlite3.connect(receipt_path(), timeout=8)) as db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS submitted (
            request_id TEXT PRIMARY KEY, digest TEXT NOT NULL, native_id TEXT)""")
        row = db.execute("SELECT * FROM submitted WHERE request_id=?", (request_id,)).fetchone()
        receipt = _receipt(row, digest) if row is not None else None
        if conversation:
            with db:
                db.execute("""CREATE TABLE IF NOT EXISTS delivery(request_id TEXT PRIMARY KEY, thread TEXT NOT NULL,
                    conversation TEXT NOT NULL, client_id TEXT NOT NULL, digest TEXT NOT NULL, preview TEXT NOT NULL, created_ms INTEGER NOT NULL,
                    turn_id TEXT, progress TEXT NOT NULL DEFAULT 'submitted', revision INTEGER NOT NULL DEFAULT 0)""")
                db.execute("CREATE INDEX IF NOT EXISTS delivery_scope ON delivery(conversation,thread)")
                db.execute("""INSERT OR IGNORE INTO delivery(request_id,thread,conversation,client_id,digest,preview,created_ms)
                    VALUES(?,?,?,?,?,?,?)""", (request_id,thread,conversation,_client_id(thread,request_id),digest,
                                              text[:200],time.time_ns() // 1_000_000))
                scope = db.execute("SELECT thread, conversation, digest FROM delivery WHERE request_id=?", (request_id,)).fetchone()
                if tuple(scope) != (thread, conversation, digest):
                    raise ValueError(localize("这条消息编号已用于其他内容，请刷新后重试。"))
        if receipt:
            return receipt
        try:
            return asyncio.run(asyncio.wait_for(_submit(db, thread, request_id, text, digest), timeout=25))
        except (TimeoutError, EOFError, BrokenPipeError) as exc:
            raise ValueError(localize("队列请求尚未确认，请用原消息重试。")) from exc
