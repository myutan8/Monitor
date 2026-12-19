import json
import pathlib
import sys
import time
import unittest
from unittest import mock


ROOT = pathlib.Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugin"
if str(PLUGIN) not in sys.path:
    sys.path.insert(0, str(PLUGIN))


class DashboardHelperTests(unittest.TestCase):
    def setUp(self):
        import dashboard_server

        self.ds = dashboard_server
        self.ds._FINGERPRINT_CACHE.clear()

    def tearDown(self):
        self.ds._FINGERPRINT_CACHE.clear()

    def test_fingerprint_ttl_coalesces_within_window(self):
        self.ds.FINGERPRINT_CACHE_TTL = 0.08
        self.ds.FINGERPRINT_ACTIVE_TTL = 0.08
        calls = []
        with mock.patch.object(self.ds, "_fingerprint_has_active_work", return_value=False), \
                mock.patch.object(self.ds, "_compute_fingerprint_uncached", side_effect=lambda sid, did: calls.append((sid, did)) or f"fp-{len(calls)}"):
            first = self.ds.compute_fingerprint("s1", "d1")
            second = self.ds.compute_fingerprint("s1", "d1")
            other = self.ds.compute_fingerprint("s2", "d1")
            self.assertEqual(first, "fp-1")
            self.assertEqual(second, "fp-1")
            self.assertEqual(other, "fp-2")
            self.assertEqual(len(calls), 2)
            time.sleep(0.1)
            third = self.ds.compute_fingerprint("s1", "d1")
            self.assertEqual(third, "fp-3")
            self.assertEqual(len(calls), 3)

    def test_fingerprint_cache_can_be_disabled(self):
        self.ds.FINGERPRINT_CACHE_TTL = 0
        with mock.patch.object(self.ds, "_fingerprint_has_active_work", return_value=False), \
                mock.patch.object(self.ds, "_compute_fingerprint_uncached", side_effect=["a", "b"]) as fn:
            self.assertEqual(self.ds.compute_fingerprint(), "a")
            self.assertEqual(self.ds.compute_fingerprint(), "b")
            self.assertEqual(fn.call_count, 2)

    def test_fingerprint_active_work_uses_short_ttl(self):
        self.ds.FINGERPRINT_CACHE_TTL = 0.8
        self.ds.FINGERPRINT_ACTIVE_TTL = 0.05
        calls = []
        with mock.patch.object(self.ds, "_fingerprint_has_active_work", return_value=True), \
                mock.patch.object(self.ds, "_compute_fingerprint_uncached", side_effect=lambda sid, did: calls.append(1) or f"active-{len(calls)}"):
            first = self.ds.compute_fingerprint("s9", "d9")
            second = self.ds.compute_fingerprint("s9", "d9")
            self.assertEqual(first, "active-1")
            self.assertEqual(second, "active-1")
            time.sleep(0.08)
            third = self.ds.compute_fingerprint("s9", "d9")
            self.assertEqual(third, "active-2")
            self.assertEqual(len(calls), 2)

    def test_panel_context_cache_hits_and_invalidates(self):
        self.ds.CONTEXT_CACHE_TTL = 5.0
        self.ds.invalidate_panel_context()
        fake = ({"conversation_id": "conv-ctx", "route_executor": "codex", "executors": {"codex": {"available": False}}, "pending_choice": None}, None)
        try:
            with mock.patch.object(self.ds.routing, "context_with_cli", return_value=fake) as fn:
                first = self.ds.panel_context("conv-ctx")
                second = self.ds.panel_context("conv-ctx")
                self.assertEqual(first["conversation_id"], "conv-ctx")
                self.assertEqual(second["conversation_id"], "conv-ctx")
                self.assertIsNot(first, second)  # cached values are returned as copies
                self.assertEqual(fn.call_count, 1)
                self.ds.invalidate_panel_context()
                self.ds.panel_context("conv-ctx")
                self.assertEqual(fn.call_count, 2)
        finally:
            self.ds.invalidate_panel_context()
            self.ds.CONTEXT_CACHE_TTL = 2.5

    def test_metrics_snapshot_tracks_requests_and_slow(self):
        before = self.ds.metrics_snapshot()
        old_slow = self.ds.SLOW_REQUEST_MS
        self.ds.SLOW_REQUEST_MS = 0.0
        try:
            self.ds._record_request("GET", "/test", 200, 12.5)
            after = self.ds.metrics_snapshot()
            self.assertEqual(after["requests"], before["requests"] + 1)
            self.assertGreaterEqual(after["slow_requests"], before["slow_requests"] + 1)
            self.assertIn("timing_avg", after)
        finally:
            self.ds.SLOW_REQUEST_MS = old_slow

    def test_quota_background_scanner_does_not_scan_in_request_thread(self):
        self.ds._QUOTA_STATE["scanned_at"] = None
        with mock.patch.object(self.ds, "_ensure_quota_scanner"), \
                mock.patch.object(self.ds, "_QUOTA_SCAN_WAKE") as wake, \
                mock.patch.object(self.ds, "_recent_quota_candidates", side_effect=AssertionError("must scan in background")) as candidates:
            self.ds.latest_codex_quota()
            wake.set.assert_called()
            candidates.assert_not_called()
        with mock.patch.object(self.ds, "_ensure_quota_scanner"), \
                mock.patch.object(self.ds, "_recent_quota_candidates", return_value=[]) as candidates:
            self.ds.latest_codex_quota(force_scan=True)
            self.assertGreaterEqual(candidates.call_count, 1)

    def test_state_database_scan_is_cached_by_directory_stamp(self):
        import tempfile

        with tempfile.TemporaryDirectory(prefix="monitor-state-db-") as tmp:
            root = pathlib.Path(tmp)
            (root / "state_1.sqlite").write_bytes(b"x")
            with mock.patch.object(self.ds, "CODEX_HOME", root), \
                    mock.patch.object(self.ds, "STATE_DB", root / "state_missing.sqlite"), \
                    mock.patch.object(self.ds.run_models, "signature", wraps=self.ds.run_models.signature) as sig:
                self.ds._STATE_DB_CACHE.update(key=None, path=None)
                first = self.ds.state_database()
                second = self.ds.state_database()
                self.assertEqual(first, root / "state_1.sqlite")
                self.assertEqual(second, first)
                self.assertEqual(sig.call_count, 1)
                self.ds._STATE_DB_CACHE.update(key=None, path=None)

    def test_monitor_update_source_is_this_fork(self):
        import updates

        self.assertEqual(updates.REPO, "myutan8/Monitor")
        self.assertTrue(updates.LATEST_API.endswith("/repos/myutan8/Monitor/releases/latest"))

    def test_reconciled_state_build_skips_duplicate_reaper_and_launcher_recovery(self):
        with mock.patch.object(self.ds.routing, "reap_interrupted") as reap, \
                mock.patch.object(self.ds, "recover_launchers") as recover:
            self.ds._build_state(1, "", "", "", "", reconciled=True)
            reap.assert_not_called()
            recover.assert_not_called()
            self.ds._build_state(1, "", "", "", "", reconciled=False)
            reap.assert_called_once()
            recover.assert_called_once()

    def test_fit_state_trims_oversized_payload(self):
        import state_payload

        events = [{"kind": "command", "cmd": "echo hi", "output": "x" * 4000} for _ in range(40)]
        state = {
            "server_time_ms": 1, "codex_quota": {"primary": {"remaining_percent": 50}},
            "sessions": [
                {"session_id": "s-one", "project": "P", "model": "m", "turns": [
                    {"turn_id": "t1", "dispatch_id": "d1", "prompt": "p" * 3000, "final_message": "f" * 3000,
                     "events": events, "files": [{"path": "a.txt", "kind": "edit"}], "started_ms": 10},
                ]},
            ],
        }
        max_bytes = 60000
        self.assertGreater(len(__import__("json").dumps(state, ensure_ascii=False).encode("utf-8")), max_bytes)
        fitted = state_payload._fit_state(state, max_bytes, "s-one", "d1")
        result_size = len(__import__("json").dumps(fitted, ensure_ascii=False).encode("utf-8"))
        self.assertLessEqual(result_size, max_bytes)
        turn = fitted["sessions"][0]["turns"][0]
        self.assertTrue(turn.get("omitted_events", 0) > 0 or all(len(e.get("output", "")) <= 900 for e in turn.get("events", [])))

    def test_ui_file_cache_returns_bytes_and_notices_unknown_file(self):
        body = self.ds.read_ui_file("app.html")
        self.assertIsInstance(body, bytes)
        self.assertIn(b"monitor-next", body)
        self.assertIs(self.ds.read_ui_file("app.html"), body)
        with self.assertRaises(OSError):
            self.ds.read_ui_file("does-not-exist.html")

    def test_list_models_normalizes_codex_and_dsh(self):
        self.assertEqual(
            sorted(self.ds.list_models("dsh")["models"][0].keys()),
            ["configured", "displayName", "efforts", "model", "model_id", "provider"],
        )
        with mock.patch.object(self.ds.model_catalog, "available_models", new=mock.AsyncMock(return_value={"models": [{"model": "m1", "displayName": "M1", "efforts": ["high"], "configured": True}]})):
            rows = self.ds.list_models("codex")["models"]
            self.assertEqual(rows, [{"model": "m1", "displayName": "M1", "efforts": ["high"], "configured": True}])


class WorkerTraceTests(unittest.TestCase):
    def test_worker_pid_update_preserves_launch_metadata(self):
        source = (PLUGIN / "dispatch_worker.py").read_text(encoding="utf-8")
        self.assertIn('launch["worker"] = os.getpid()', source)
        self.assertIn('UPDATE jobs SET trace=? WHERE id=?"', source)
        self.assertNotIn('json.dumps({"worker": os.getpid()})', source)


class OpsScriptTests(unittest.TestCase):
    def test_ops_scripts_set_environment_and_verify_owner(self):
        ops = ROOT / "ops" if (ROOT / "ops").is_dir() else ROOT.parent / "ops"
        common = (ops / "monitor-common.ps1").read_text(encoding="utf-8")
        self.assertIn("$env:CODEX_HOME = Join-Path $env:USERPROFILE '.codex'", common)
        self.assertIn("InstalledServer", common)
        self.assertIn("SourceServer", common)
        stop = (ops / "stop-monitor.ps1").read_text(encoding="utf-8")
        self.assertIn("Get-MonitorOwner", stop)
        start = (ops / "start-monitor.ps1").read_text(encoding="utf-8")
        self.assertIn("Set-MonitorEnvironment", start)
        self.assertIn("Stop-Process", start)


class EventFollowupTests(unittest.TestCase):
    def test_host_ready_is_cached_and_provided_value_skips_host_read(self):
        import event_followup

        event_followup._HOST_READY_CACHE.clear()
        with mock.patch.object(event_followup, "host_state", return_value=("ready", object())) as fn:
            self.assertTrue(event_followup.host_ready("conv-cache", ttl=5))
            self.assertTrue(event_followup.host_ready("conv-cache", ttl=5))
            fn.assert_called_once_with("conv-cache")
        with mock.patch.object(event_followup, "host_state", side_effect=AssertionError("must not read host state in tx")):
            self.assertFalse(event_followup.available(None, "conv-cache", host_ready_value=False))


class ModelFingerprintV2Tests(unittest.TestCase):
    def setUp(self):
        import model_fingerprint
        self.mf = model_fingerprint

    def _sample(self, counts):
        numbers = []
        for digit, count in counts.items():
            numbers.extend([int(digit)] * count)
        self.assertEqual(len(numbers), 300)
        text = '{"numbers":[' + ",".join(map(str, numbers)) + "]}"
        return self.mf.extract(text, {"input_tokens": 10, "output_tokens": 300})

    def test_v2_extract_and_baseline_states(self):
        sample = self._sample({**{str(i): 33 for i in range(1, 10)}, "1": 36})
        self.assertTrue(sample["valid_count"])
        self.assertEqual(sample["count"], 300)
        base, first = self.mf.compare({}, sample, 1000, 10)
        self.assertEqual(first["status"], "established")
        self.assertEqual(first["probe"], "numbers300")
        self.assertEqual(base["samples"], 1)
        base2, second = self.mf.compare(base, sample, 1100, 11)
        self.assertEqual(second["status"], "collecting")
        self.assertEqual(base2["samples"], 2)
        skewed = self._sample({**{str(i): 20 for i in range(1, 10)}, "1": 140})
        _, third = self.mf.compare(base2, skewed, 1200, 12)
        self.assertEqual(third["status"], "drift")
        self.assertGreater(third["jsd"], 0.025)
        _, same = self.mf.compare(base2, sample, 1200, 12)
        self.assertEqual(same["status"], "match")

    def test_v2_invalid_output_is_insufficient(self):
        bad = self.mf.extract('{"numbers":[1,2,3]}')
        self.assertFalse(bad["valid_count"])
        base, report = self.mf.compare({}, bad, 100, 1)
        self.assertEqual(report["status"], "insufficient")
        self.assertEqual(base, {})


class OrchestrationTests(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile
        import routing
        import orchestration

        self.os = os
        self.tmp = tempfile.TemporaryDirectory(prefix="monitor-orch-unit-")
        self.addCleanup(self.tmp.cleanup)
        self.env = mock.patch.dict(os.environ, {"CODEX_HOME": self.tmp.name,
                                                "ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY": "0"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.routing = routing
        self.o = orchestration
        self.o._LAST_TIMEOUT_CHECK = 0.0
        with routing.connection(True) as db:
            db.execute("""INSERT INTO jobs(id,conversation,prompt,cwd,mode,effort,resume,executor,status,
                          created,started,updated,trace,attempt_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                       ("job-a", "conv-a", "prompt", str(self.tmp.name), "read-only", "low", "", "codex", "running",
                        1, 1, 1, "{}", "att-1"))

    def _question(self, command):
        payload = {"approval_method": "item/commandExecution/requestApproval", "command": command,
                   "questions": [{"id": "decision", "question": "是否允许", "options": [
                       {"label": "允许本次操作", "description": ""}, {"label": "拒绝本次操作", "description": ""}]}]}
        return self.routing.record_question("conv-a", "job-a", attempt_id="att-1", kind="approval",
            source="codex_approval", source_event_key="rpc:" + command, reply_route="live_rpc", payload=payload)

    def _dsh_question(self, meta=None, key="dsh"):
        payload = {"approval": True,
                   "questions": [{"id": "decision", "header": "DSH 原生审批",
                                  "question": "git status\n需要批准", "options": [
                                      {"label": "允许本次操作"}, {"label": "拒绝本次操作"}, {"label": "取消本次操作"}]}]}
        if meta is not None:
            payload["approval_meta"] = meta
        return self.routing.record_question("conv-a", "job-a", attempt_id="att-1", kind="approval",
            source="dsh_question", source_event_key="dsh:" + key, reply_route="dsh_bridge", payload=payload)

    def test_readonly_classifier_is_conservative(self):
        self.assertTrue(self.o.is_readonly_command("git status --short"))
        self.assertTrue(self.o.is_readonly_command("Get-ChildItem -Force"))
        self.assertTrue(self.o.is_readonly_command("cat file.txt"))
        self.assertFalse(self.o.is_readonly_command("rm -rf build"))
        self.assertFalse(self.o.is_readonly_command("ls; rm -rf x"))
        self.assertFalse(self.o.is_readonly_command("echo hi > a.txt"))
        self.assertFalse(self.o.is_readonly_command("python -c 'print(1)'"))
        self.assertFalse(self.o.is_readonly_command("git diff --output=patch.txt"))
        self.assertFalse(self.o.is_readonly_command("find . -fprint out.txt"))
        self.assertFalse(self.o.is_readonly_command("rg --pre=sh pattern"))

    def test_unknown_approval_labels_are_left_for_human(self):
        self.o.save_approval_policy("conv-a", "auto_all", 0, "deny")
        payload = {"approval_method": "item/commandExecution/requestApproval", "command": "echo hi",
                   "questions": [{"id": "decision", "question": "是否允许", "options": [
                       {"label": "Custom Yes", "description": ""}, {"label": "Custom No", "description": ""}]}]}
        q = self.routing.record_question("conv-a", "job-a", attempt_id="att-1", kind="approval",
            source="codex_approval", source_event_key="rpc:custom", reply_route="live_rpc", payload=payload)
        self.assertEqual(self.o.auto_resolve_approval("conv-a", "job-a", q["question_id"], "att-1", q), "asked")
        with self.routing.connection() as db:
            self.assertEqual(db.execute("SELECT state FROM questions WHERE dispatch_id='job-a' AND question_id=?",
                                        (q["question_id"],)).fetchone()[0], "open")
        self.assertIn("asked", [row["action"] for row in self.o.list_approval_audit("conv-a")])

    def test_approval_policy_auto_readonly_allows_read_and_asks_write(self):
        self.o.save_approval_policy("conv-a", "auto_readonly", 0, "deny")
        read = self._question("git status --short")
        self.assertEqual(self.o.auto_resolve_approval("conv-a", "job-a", read["question_id"], "att-1", read), "auto_allow")
        with self.routing.connection() as db:
            reply = db.execute("SELECT state,origin FROM question_replies WHERE dispatch_id='job-a' AND question_id=?",
                               (read["question_id"],)).fetchone()
            self.assertEqual(reply["state"], "accepted")
        write = self._question("rm -rf build")
        self.assertEqual(self.o.auto_resolve_approval("conv-a", "job-a", write["question_id"], "att-1", write), "asked")
        audit = self.o.list_approval_audit("conv-a")
        actions = {row["question_id"]: row["action"] for row in audit}
        self.assertEqual(actions[read["question_id"]], "auto_allow")
        self.assertEqual(actions[write["question_id"]], "asked")
        self.o.save_approval_policy("conv-a", "deny_all", 0, "deny")
        denied = self._question("Get-ChildItem")
        self.assertEqual(self.o.auto_resolve_approval("conv-a", "job-a", denied["question_id"], "att-1", denied), "auto_deny")
        self.assertEqual(self.o.get_approval_policy("conv-a")["mode"], "deny_all")

    def test_dsh_auto_readonly_trusts_only_structured_readonly_tool_names(self):
        self.o.save_approval_policy("conv-a", "auto_readonly", 0, "deny")
        read = self._dsh_question({"tool_name": "grep", "call_id": "call-1"}, "read")
        self.assertEqual(self.o.classify_approval_risk(read)[0], "read_only")
        self.assertEqual(self.o.auto_resolve_approval("conv-a", "job-a", read["question_id"], "att-1", read), "auto_allow")
        shell = self._dsh_question({"tool_name": "bash", "call_id": "call-2"}, "shell")
        self.assertEqual(self.o.classify_approval_risk(shell)[0], "unknown")
        self.assertEqual(self.o.auto_resolve_approval("conv-a", "job-a", shell["question_id"], "att-1", shell), "asked")
        # A question text that looks like a read-only command is not structured
        # metadata and must never be auto-approved.
        text_only = self._dsh_question(None, "text")
        self.assertEqual(self.o.classify_approval_risk(text_only)[0], "unknown")
        self.assertEqual(self.o.auto_resolve_approval("conv-a", "job-a", text_only["question_id"], "att-1", text_only), "asked")
        # Explicit auto_all / deny_all still work for DSH approval questions.
        self.o.save_approval_policy("conv-a", "auto_all", 0, "deny")
        allow = self._dsh_question({"tool_name": "bash"}, "all")
        self.assertEqual(self.o.auto_resolve_approval("conv-a", "job-a", allow["question_id"], "att-1", allow), "auto_allow")
        self.o.save_approval_policy("conv-a", "deny_all", 0, "deny")
        deny = self._dsh_question({"tool_name": "grep"}, "deny")
        self.assertEqual(self.o.auto_resolve_approval("conv-a", "job-a", deny["question_id"], "att-1", deny), "auto_deny")

    def test_approval_timeout_auto_denies(self):
        self.o.save_approval_policy("conv-a", "ask_all", 1, "deny")
        q = self._question("Get-ChildItem")
        self.assertEqual(self.o.auto_resolve_approval("conv-a", "job-a", q["question_id"], "att-1", q), "asked")
        with self.routing.connection(True) as db:
            db.execute("UPDATE questions SET created_ms=created_ms-5000 WHERE dispatch_id='job-a' AND question_id=?",
                       (q["question_id"],))
        self.o._LAST_TIMEOUT_CHECK = 0.0
        actions = self.o.enforce_approval_timeouts("job-a", "att-1")
        self.assertIn(q["question_id"], actions)
        audit = self.o.list_approval_audit("conv-a")
        self.assertIn("timeout_deny", [row["action"] for row in audit])

    def test_lease_lifecycle_and_conflict_release(self):
        with self.routing.connection(True) as db:
            self.o.acquire_lease(db, "thread-1", "codex", "job-a", "att-1", "conv-a", pid=4321)
        leases = self.o.list_leases("conv-a")
        self.assertEqual(leases[0]["thread_id"], "thread-1")
        self.assertEqual(leases[0]["state"], "active")
        self.assertIn("thread-1", [item[0] for item in self.o.lease_snapshot()])
        with self.routing.connection(True) as db:
            db.execute("UPDATE thread_leases SET owner='external', state='conflict' WHERE thread_id='thread-1'")
        result = self.o.release_lease_safe("thread-1", "conv-a")
        self.assertTrue(result["was_conflict"])
        self.assertEqual(self.o.list_leases("conv-a"), [])
        # A live running Monitor lease cannot be released from the panel.
        with self.routing.connection(True) as db:
            self.o.acquire_lease(db, "thread-2", "codex", "job-a", "att-1", "conv-a", pid=999999)
        with self.assertRaises(ValueError):
            self.o.release_lease_safe("thread-2", "conv-a")

    def test_expire_leases_only_marks_dead_job_lease(self):
        with self.routing.connection(True) as db:
            self.o.acquire_lease(db, "thread-exp", "codex", "job-a", "att-1", "conv-a", pid=4321)
            db.execute("UPDATE thread_leases SET heartbeat_ms=heartbeat_ms-60000, acquired_ms=acquired_ms-60000 WHERE thread_id='thread-exp'")
        # A still-running job keeps its stale lease for the UI warning; only an ended job is expired.
        self.assertEqual(self.o.expire_leases(), 0)
        with self.routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='aborted' WHERE id='job-a'")
        self.assertEqual(self.o.expire_leases(), 1)
        self.assertEqual(self.o.list_leases("conv-a"), [])

    def test_permission_defaults_are_workspace_write_and_frozen_on_jobs(self):
        import codex_app_server
        with self.routing.connection(True) as db:
            self.assertEqual(self.routing.conversation_write_sandbox(db, "conv-a"), "workspace-write")
            self.assertEqual(self.routing.conversation_write_sandbox(db, ""), "workspace-write")
        self.assertEqual(self.routing.save_write_sandbox("conv-a", "read-only"), "read-only")
        with self.routing.connection() as db:
            self.assertEqual(self.routing.conversation_write_sandbox(db, "conv-a"), "read-only")
        job = {"cwd": str(self.tmp.name), "mode": "write", "write_sandbox": "workspace-write",
               "codex_speed": "inherit", "resume": ""}
        params = codex_app_server.thread_params(job, "gpt-6.3-astra")
        self.assertEqual(params["sandbox"], "workspace-write")
        self.assertEqual(params["approvalPolicy"], "on-request")
        params_full = codex_app_server.thread_params({**job, "write_sandbox": "full-access"}, "gpt-6.3-astra")
        self.assertEqual(params_full["sandbox"], "danger-full-access")
        self.assertEqual(params_full["approvalPolicy"], "never")
        params_read = codex_app_server.thread_params({"cwd": str(self.tmp.name), "mode": "read-only",
                                                      "write_sandbox": "full-access", "codex_speed": "inherit", "resume": ""}, "")
        self.assertEqual(params_read["sandbox"], "read-only")
        self.assertEqual(params_read["approvalPolicy"], "on-request")
        self.assertEqual(self.routing.job_sandbox({"mode": "read-only", "write_sandbox": "full-access"}), "read-only")
        self.assertEqual(self.routing.job_sandbox({"mode": "write", "write_sandbox": "read-only"}), "read-only")

    def test_retry_tick_pauses_codex_when_switch_plan_active(self):
        with self.routing.connection(True) as db:
            cols = [r[1] for r in db.execute("PRAGMA table_info(jobs)")]
            base = dict(db.execute("SELECT * FROM jobs WHERE id='job-a'").fetchone())
            row = {c: base.get(c) for c in cols}
            row.update(id="codex-due", executor="codex", mode="read-only", status="failed",
                       attempt_count=1, max_attempts=3, retry_state="scheduled", dead_letter=0,
                       next_retry_ms=1, trace=json.dumps({"events": []}))
            db.execute(f"INSERT INTO jobs ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})", [row[c] for c in cols])
        import account_bridge
        with mock.patch.object(account_bridge, "switch_plan_active", return_value=True), \
                mock.patch.object(self.routing, "start_job") as start_job:
            summary = self.o.process_retry_tick(launch=True)
            self.assertGreaterEqual(summary["paused"], 1)
            self.assertEqual(summary["launched"], 0)
            start_job.assert_not_called()

    def test_retry_classification_schedule_and_dead_letter(self):
        with self.routing.connection(True) as db:
            cols = [r[1] for r in db.execute("PRAGMA table_info(jobs)")]
            base = {r["id"]: dict(r) for r in db.execute("SELECT * FROM jobs LIMIT 1")}["job-a"]
            def add(job_id, mode, trace):
                row = {k: base.get(k) for k in cols}
                row.update(id=job_id, mode=mode, status="failed", attempt_count=1, max_attempts=3, retry_state="",
                           dead_letter=0, next_retry_ms=None, trace=json.dumps(trace))
                db.execute(f"INSERT INTO jobs ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})", [row[c] for c in cols])
            add("fail-cap", "read-only", {"events": [{"kind": "commentary", "text": "server is overloaded (capacity)"}]})
            add("fail-write", "write", {"workdir": "x", "events": [
                {"kind": "command", "cmd": "echo hi"}, {"kind": "commentary", "text": "capacity error"}]})
            add("fail-writer", "write", {"events": [{"kind": "commentary", "text": "thread/resume: already has an active writer"}]})
        summary = self.o.process_retry_tick(launch=False)
        self.assertEqual(summary["analyzed"], 3)
        self.assertEqual(summary["scheduled"], 2)
        self.assertEqual(summary["dead_letter"], 1)
        queue = self.o.list_retry_jobs("conv-a")
        by_id = {row["id"]: row for row in queue["jobs"]}
        self.assertEqual(by_id["fail-cap"]["retry_state"], "scheduled")
        self.assertEqual(by_id["fail-cap"]["last_error_kind"], "capacity")
        self.assertGreater(by_id["fail-cap"]["next_retry_ms"], 0)
        self.assertEqual(by_id["fail-writer"]["last_error_kind"], "active_writer")
        self.assertEqual(by_id["fail-write"]["retry_state"], "dead_letter")
        self.assertEqual(by_id["fail-write"]["last_error_kind"], "capacity")
        self.o.abandon_job("conv-a", "fail-cap")
        self.assertEqual(self.o.list_retry_jobs("conv-a")["summary"]["scheduled"], 1)

    def test_manual_retry_uses_safe_retry_and_failed_relaunch_dead_letters(self):
        with self.routing.connection(True) as db:
            cols = [r[1] for r in db.execute("PRAGMA table_info(jobs)")]
            base = dict(db.execute("SELECT * FROM jobs WHERE id='job-a'").fetchone())
            def add(job_id, **overrides):
                row = {c: base.get(c) for c in cols}
                row.update(id=job_id, mode="read-only", status="failed", attempt_count=3, max_attempts=3,
                           retry_state="dead_letter", dead_letter=1, next_retry_ms=None,
                           trace=json.dumps({"events": [{"kind": "commentary", "text": "capacity exceeded"}]}))
                row.update(overrides)
                db.execute(f"INSERT INTO jobs ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})", [row[c] for c in cols])
            add("fail-manual")
            add("fail-relaunch", retry_state="scheduled", dead_letter=0, attempt_count=1, max_attempts=3,
                next_retry_ms=1)
        with mock.patch.object(self.routing, "start_job") as start_job:
            result = self.o.manual_retry("conv-a", "fail-manual")
            self.assertTrue(result["ok"])
            args, kwargs = start_job.call_args
            self.assertEqual(args[1], "fail-manual")
            self.assertEqual(kwargs.get("retry"), True)
        with self.routing.connection() as db:
            self.assertGreaterEqual(db.execute("SELECT max_attempts FROM jobs WHERE id='fail-manual'").fetchone()[0], 4)
        with mock.patch.object(self.routing, "start_job", side_effect=ValueError("thread busy")):
            now = self.routing.now_ms() + 1000
            for _ in range(3):
                self.o._relaunch_job("fail-relaunch", manual=False, now=now)
                with self.routing.connection() as db:
                    nxt = db.execute("SELECT next_retry_ms FROM jobs WHERE id='fail-relaunch'").fetchone()[0]
                now = (nxt or now) + 1
        with self.routing.connection() as db:
            row = db.execute("SELECT retry_state,dead_letter,schedule_failures,last_error FROM jobs WHERE id='fail-relaunch'").fetchone()
            self.assertEqual(row["retry_state"], "dead_letter")
            self.assertEqual(row["dead_letter"], 1)
            self.assertIn("thread busy", row["last_error"])

    def test_dispatch_gate_defaults_closed_and_persists_per_conversation(self):
        import dispatch_gate
        self.assertFalse(dispatch_gate.is_enabled("conv-gate"))
        with self.assertRaises(dispatch_gate.DispatchGateClosed) as caught:
            dispatch_gate.require_enabled("conv-gate")
        self.assertEqual(caught.exception.code, "dispatch_gate_closed")
        changed = dispatch_gate.set_enabled("conv-gate", True)
        self.assertTrue(changed["dispatch_enabled"])
        self.assertTrue(dispatch_gate.is_enabled("conv-gate"))
        self.assertFalse(dispatch_gate.is_enabled("conv-other"))
        self.assertTrue(dispatch_gate.gate_path().is_file())
        dispatch_gate.set_enabled("conv-gate", False)
        self.assertFalse(dispatch_gate.is_enabled("conv-gate"))

    def test_dispatch_gate_blocks_new_dispatch_switch_and_continue(self):
        import dispatch_gate
        with self.assertRaises(dispatch_gate.DispatchGateClosed):
            self.routing.prepare("conv-gate", "gate-job-1", "prompt", self.tmp.name,
                                 mode="read-only", effort="low", followup_mode="timer")
        with self.routing.connection() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM jobs WHERE id='gate-job-1'").fetchone())
        with self.assertRaises(dispatch_gate.DispatchGateClosed):
            self.routing.choose("conv-gate", "dsh")
        with self.assertRaises(dispatch_gate.DispatchGateClosed):
            self.routing.continue_dispatch("conv-gate", "job-a", "gate-child", "hello")
        dispatch_gate.set_enabled("conv-gate", True)
        with mock.patch.object(self.routing, "executable", return_value=True), \
                mock.patch.object(self.routing, "reap_interrupted", return_value=None), \
                mock.patch.object(self.routing, "start_job") as start_job:
            receipt = self.routing.prepare("conv-gate", "gate-job-1", "prompt", self.tmp.name,
                                           mode="read-only", effort="low", followup_mode="timer")
            self.assertEqual(receipt["status"], "pending")
            start_job.assert_not_called()
        dispatch_gate.set_enabled("conv-gate", False)
        with self.assertRaises(dispatch_gate.DispatchGateClosed):
            self.routing.choose("conv-gate", "dsh", "gate-job-1")

    def test_retry_tick_respects_dispatch_gate(self):
        import account_bridge
        import dispatch_gate
        with self.routing.connection(True) as db:
            cols = [r[1] for r in db.execute("PRAGMA table_info(jobs)")]
            base = dict(db.execute("SELECT * FROM jobs WHERE id='job-a'").fetchone())
            row = {c: base.get(c) for c in cols}
            row.update(id="gate-due", conversation="conv-gate", executor="codex", mode="read-only",
                       status="failed", attempt_count=1, max_attempts=3, retry_state="scheduled",
                       dead_letter=0, next_retry_ms=1, trace=json.dumps({"events": []}))
            db.execute(f"INSERT INTO jobs ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})", [row[c] for c in cols])
        with mock.patch.object(account_bridge, "switch_plan_active", return_value=False), \
                mock.patch.object(self.routing, "start_job") as start_job:
            summary = self.o.process_retry_tick(launch=True)
            self.assertGreaterEqual(summary["paused"], 1)
            self.assertEqual(summary["launched"], 0)
            start_job.assert_not_called()
        dispatch_gate.set_enabled("conv-gate", True)
        with mock.patch.object(account_bridge, "switch_plan_active", return_value=False), \
                mock.patch.object(self.routing, "start_job") as start_job:
            summary = self.o.process_retry_tick(launch=True)
            self.assertEqual(summary["launched"], 1)
            start_job.assert_called_once()

    def test_retry_tick_idle_skips_write_transaction_and_is_single_flight(self):
        import dispatch_log

        calls = []
        real_connection = self.routing.connection

        def recording_connection(write=False):
            calls.append(bool(write))
            return real_connection(write)

        with mock.patch.object(self.routing, "connection", side_effect=recording_connection):
            summary = self.o.process_retry_tick(launch=False)
        self.assertEqual(summary["analyzed"], 0)
        self.assertFalse(any(calls), "idle retry tick must not open a write transaction")
        lock_path = self.routing.codex_home() / "monitor-retry-scheduler.lock"
        with dispatch_log.locked(lock_path, wait=True):
            busy = self.o.process_retry_tick(launch=False)
        self.assertEqual(busy["analyzed"], 0)
        self.assertEqual(busy["scheduled"], 0)

    def test_fingerprint_reaps_interrupted_workers_at_a_throttled_rate(self):
        old_last, old_seconds = self.routing._FINGERPRINT_REAP_LAST, self.routing._FINGERPRINT_REAP_SECONDS
        try:
            self.routing._FINGERPRINT_REAP_LAST = 0.0
            self.routing._FINGERPRINT_REAP_SECONDS = 60.0
            with mock.patch.object(self.routing, "reap_interrupted") as reap:
                self.routing.fingerprint()
                self.routing.fingerprint()
                self.assertEqual(reap.call_count, 1)
        finally:
            self.routing._FINGERPRINT_REAP_LAST = old_last
            self.routing._FINGERPRINT_REAP_SECONDS = old_seconds

    def test_clear_project_records_preview_confirm_and_safety(self):
        import conversation_delete

        def resolver(cwd):
            text = str(cwd or "")
            return (text.casefold(), text, pathlib.PureWindowsPath(text).name if text else "", False)

        with self.routing.connection(True) as db:
            cols = [r[1] for r in db.execute("PRAGMA table_info(jobs)")]
            base = dict(db.execute("SELECT * FROM jobs WHERE id='job-a'").fetchone())

            def add(job_id, cwd, status):
                row = {c: base.get(c) for c in cols}
                row.update(id=job_id, conversation="conv-project-test", cwd=cwd, executor="codex",
                           mode="read-only", status=status, updated=2, trace=json.dumps({"events": []}))
                db.execute(f"INSERT INTO jobs ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
                           [row[c] for c in cols])

            add("proj-a-1", r"C:\fake\ProjA", "completed")
            add("proj-a-2", r"C:\fake\ProjA", "aborted")
            add("proj-b-1", r"C:\fake\ProjB", "completed")
        preview = conversation_delete.clear_project_records(r"C:\FAKE\proja", resolve=resolver)
        self.assertEqual(preview["count"], 2)
        self.assertTrue(preview["confirmation"])
        with self.assertRaises(ValueError):
            conversation_delete.clear_project_records(r"C:\FAKE\proja", confirmation="wrong", resolve=resolver)
        done = conversation_delete.clear_project_records(
            r"C:\FAKE\proja", confirmation=preview["confirmation"], resolve=resolver)
        self.assertTrue(done["cleared"])
        self.assertEqual(done["count"], 2)
        with self.routing.connection() as db:
            ids = {row[0] for row in db.execute("SELECT id FROM jobs")}
            self.assertNotIn("proj-a-1", ids)
            self.assertNotIn("proj-a-2", ids)
            self.assertIn("proj-b-1", ids)
            self.assertIn("job-a", ids)
        with self.assertRaises(ValueError):
            conversation_delete.clear_project_records(str(self.tmp.name).casefold(), resolve=resolver)


class AccountBridgeTests(unittest.TestCase):
    def setUp(self):
        import datetime
        import os
        import pathlib
        import tempfile
        import time

        self.tmp = tempfile.TemporaryDirectory(prefix="monitor-account-bridge-")
        self.addCleanup(self.tmp.cleanup)
        root = pathlib.Path(self.tmp.name)
        self.codex = root / "codex"
        self.codex.mkdir()
        self.local = root / "local"
        (self.local / "CodexPanel" / "panel").mkdir(parents=True)
        self.env = mock.patch.dict(os.environ, {
            "CODEX_HOME": str(self.codex),
            "LOCALAPPDATA": str(self.local),
            "CODEXPANEL_DATA_DIR": "",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        import account_bridge
        self.ab = account_bridge
        self._old_threshold = self.ab.THRESHOLD_PERCENT
        self._old_release = self.ab.RELEASE_PERCENT
        self.ab.THRESHOLD_PERCENT = 6.0
        self.ab.RELEASE_PERCENT = 10.0
        self.addCleanup(setattr, self.ab, "THRESHOLD_PERCENT", self._old_threshold)
        self.addCleanup(setattr, self.ab, "RELEASE_PERCENT", self._old_release)
        self.now = int(time.time() * 1000)
        self.now_local = datetime.datetime.fromtimestamp(self.now / 1000).strftime("%Y-%m-%d %H:%M")
        self.old_local = datetime.datetime.fromtimestamp(self.now / 1000 - 7200).strftime("%Y-%m-%d %H:%M")
        self.panel_dir = self.local / "CodexPanel" / "panel"

    def _auth(self, account_id, email):
        (self.codex / "auth.json").write_text(json.dumps({"email": email, "tokens": {"account_id": account_id}}), encoding="utf-8")

    def _panel(self, accounts, switches):
        (self.panel_dir / "meta.json").write_text(json.dumps({"accounts": accounts}), encoding="utf-8")
        (self.panel_dir / "switch_log.json").write_text(json.dumps(switches), encoding="utf-8")

    def _quota(self, remaining, updated_ms):
        used = round(100 - remaining, 1)
        return {"limit_id": "codex", "plan_type": "plus",
                "primary": {"used_percent": used, "remaining_percent": remaining, "window_minutes": 300, "resets_at_ms": None},
                "secondary": {"used_percent": 10, "remaining_percent": 90, "window_minutes": 10080, "resets_at_ms": None},
                "updated_ms": updated_ms}

    def test_threshold_plan_and_release_hysteresis(self):
        self._auth("acc-a", "a@example.com")
        self._panel({}, [])
        quota = self._quota(5.0, self.now)
        merged, summary = self.ab.evaluate(quota, now_ms=self.now)
        self.assertTrue(summary["plan_active"])
        self.assertEqual(summary["remaining_percent"], 5.0)
        self.assertEqual(summary["quota_source"], "monitor")
        # Between threshold (6) and release (10): stay paused.
        _, mid = self.ab.evaluate(self._quota(8.0, self.now + 1), now_ms=self.now + 1)
        self.assertTrue(mid["plan_active"])
        # Above release: resume.
        _, high = self.ab.evaluate(self._quota(11.0, self.now + 2), now_ms=self.now + 2)
        self.assertFalse(high["plan_active"])
        # Boundary at exactly 6% triggers.
        _, boundary = self.ab.evaluate(self._quota(6.0, self.now + 3), now_ms=self.now + 3)
        self.assertTrue(boundary["plan_active"])

    def test_panel_json_is_cached_by_file_signatures(self):
        self._panel({"acc-a": {}}, [])
        first = self.ab._read_panel()
        with mock.patch.object(self.ab, "_read_json", wraps=self.ab._read_json) as read:
            second = self.ab._read_panel()
            self.assertEqual(read.call_count, 0)
            self.assertEqual(second["accounts"], first["accounts"])
            self._panel({"acc-bb": {}}, [])
            third = self.ab._read_panel()
            self.assertEqual(read.call_count, 3)
            self.assertEqual(list(third["accounts"]), ["acc-bb"])

    def test_auth_summary_is_cached_by_file_signature(self):
        self._auth("acc-a", "a@example.com")
        first = self.ab._read_auth()
        with mock.patch.object(self.ab, "_read_json", wraps=self.ab._read_json) as read:
            second = self.ab._read_auth()
            self.assertEqual(read.call_count, 0)
            self.assertEqual(second["account_id"], first["account_id"])
            self._auth("acc-bb", "b@example.com")
            third = self.ab._read_auth()
            self.assertEqual(read.call_count, 1)
            self.assertEqual(third["account_id"], "acc-bb")
            self.assertEqual(third["email"], "b@example.com")

    def test_switch_state_is_cached_by_file_signature(self):
        self._auth("acc-a", "a@example.com")
        self._panel({}, [])
        first = self.ab._load_state()
        with mock.patch.object(self.ab, "_read_json", wraps=self.ab._read_json) as read:
            second = self.ab._load_state()
            self.assertEqual(read.call_count, 0)
            self.assertEqual(second.get("switch_seq"), first.get("switch_seq"))
            second["switch_seq"] = 999
            third = self.ab._load_state()
            self.assertNotEqual(third.get("switch_seq"), 999)
            self.ab._save_state({**first, "switch_seq": 7})
            loaded = self.ab._load_state()
            self.assertEqual(read.call_count, 1)
            self.assertEqual(loaded["switch_seq"], 7)

    def test_panel_quota_newer_than_monitor_drives_plan(self):
        self._auth("acc-a", "a@example.com")
        self._panel({"acc-a": {"cached_5h_used": 95, "cached_week_used": 20,
                               "cached_quota_at": self.now_local}}, [])
        merged, summary = self.ab.evaluate(self._quota(50.0, self.now - 3_600_000), now_ms=self.now)
        self.assertEqual(summary["quota_source"], "codexpanel")
        self.assertEqual(summary["remaining_percent"], 5.0)
        self.assertTrue(summary["plan_active"])
        self.assertEqual(merged["primary"]["used_percent"], 95.0)

    def test_switch_detection_resets_plan_and_uses_new_account_quota(self):
        self._auth("acc-a", "a@example.com")
        self._panel({"acc-a": {"cached_5h_used": 97, "cached_quota_at": self.now_local}},
                    [{"ts": "2026-12-17T12:00:00Z", "to_id": "acc-a", "to": "a@example.com"}])
        _, first = self.ab.evaluate(self._quota(3.0, self.now - 3_600_000), now_ms=self.now)
        self.assertTrue(first["plan_active"])
        self.assertEqual(first["remaining_percent"], 3.0)
        # User switches in CodexPanel: auth.json and switch_log update separately.
        self._auth("acc-b", "b@example.com")
        self._panel({
            "acc-a": {"cached_5h_used": 97, "cached_quota_at": self.now_local},
            "acc-b": {"cached_5h_used": 10, "cached_week_used": 12, "cached_quota_at": self.now_local},
        }, [
            {"ts": "2026-12-17T12:00:00Z", "to_id": "acc-a", "to": "a@example.com"},
            {"ts": "2026-12-18T12:00:00Z", "to_id": "acc-b", "to": "b@example.com"},
        ])
        _, switched = self.ab.evaluate(self._quota(3.0, self.now - 3_600_000), now_ms=self.now)
        self.assertFalse(switched["plan_active"])
        self.assertEqual(switched["remaining_percent"], 90.0)
        self.assertEqual(switched["quota_source"], "codexpanel")
        self.assertEqual(switched["switch_seq"], 1)
        self.assertEqual(switched["account"]["email"], "b@example.com")
        self.assertEqual(switched["last_switch"]["to_id"], "acc-b")
        # Repeated evaluation does not double-count the same switch.
        _, again = self.ab.evaluate(self._quota(3.0, self.now - 3_600_000), now_ms=self.now + 1)
        self.assertEqual(again["switch_seq"], 1)
        # A new switch back to an exhausted account re-arms the plan.
        self._auth("acc-a", "a@example.com")
        self._panel({
            "acc-a": {"cached_5h_used": 97, "cached_quota_at": self.now_local},
            "acc-b": {"cached_5h_used": 10, "cached_quota_at": self.now_local},
        }, [
            {"ts": "2026-12-17T12:00:00Z", "to_id": "acc-a", "to": "a@example.com"},
            {"ts": "2026-12-18T12:00:00Z", "to_id": "acc-b", "to": "b@example.com"},
            {"ts": "2026-12-18T13:00:00Z", "to_id": "acc-a", "to": "a@example.com"},
        ])
        # The debounce window collapses the two writes of one CodexPanel switch,
        # but a later genuine switch clears the old plan and re-evaluates quota.
        _, back = self.ab.evaluate(self._quota(3.0, self.now - 3_600_000), now_ms=self.now + 20000)
        self.assertEqual(back["account"]["email"], "a@example.com")
        self.assertTrue(back["plan_active"])
        self.assertEqual(back["remaining_percent"], 3.0)

if __name__ == "__main__":
    unittest.main()
