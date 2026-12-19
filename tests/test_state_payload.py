import copy
import json
import pathlib
import sys
import unittest
from unittest import mock


PLUGIN = pathlib.Path(__file__).resolve().parents[1] / "plugin"
if str(PLUGIN) not in sys.path:
    sys.path.insert(0, str(PLUGIN))

import state_payload


def wire(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def snapshot(events, **fields):
    turn = dict(turn_id="t", dispatch_id="d", events=events, **fields)
    return {"sessions": [{"session_id": "s", "turns": [turn]}]}


class StatePayloadTests(unittest.TestCase):
    def test_http_encodes_fitting_state_only_once(self):
        import dashboard_server as dashboard

        state = snapshot([{"kind": "command", "output": "记录🚀\n" * 500}])
        state["codex_quota"] = None
        handler = mock.Mock(path="/api/state?conversation_id=")
        with mock.patch.object(dashboard, "preferred_language", return_value="zh-CN"), \
                mock.patch.object(dashboard, "compute_fingerprint", return_value="stamp"), \
                mock.patch.object(dashboard, "build_state", return_value=state), \
                mock.patch.object(dashboard, "_METRICS", copy.deepcopy(dashboard._METRICS)), \
                mock.patch.object(json, "dumps", wraps=json.dumps) as dumps:
            dashboard.DashboardHandler.do_GET(handler)
        self.assertEqual(sum(call.args[0] is state for call in dumps.call_args_list), 1)
        self.assertNotIn("codex_quota", state)
        expected = wire(state)
        handler._write_body.assert_called_once_with(expected)
        handler.send_header.assert_any_call("Content-Length", str(len(expected)))

    def test_http_body_matches_normalized_state_and_discards_oversized_bytes(self):
        data = snapshot([{"kind": "command", "output": "\ud800中文" * 1000}])
        normalized = snapshot([{"kind": "command", "output": "?中文" * 1000}])
        size = len(wire(normalized))
        state, body = state_payload._fit_state_with_body(copy.deepcopy(data), size)
        self.assertEqual(state, normalized)
        self.assertEqual(body, wire(normalized))
        fitted, body = state_payload._fit_state_with_body(data, size - 1)
        self.assertIsNone(body)
        self.assertEqual(fitted, state_payload._fit_state(normalized, size - 1))
        self.assertLessEqual(len(wire(fitted)), size - 1)

    def test_full_budget_keeps_original_long_fields(self):
        state = snapshot([
            {"kind": "command", "output": "x" * 2000},
            {"kind": "file_change", "changes": [{"diff": "改" * 3000}]},
        ])
        original = wire(state)
        self.assertEqual(wire(state_payload._fit_state(state, len(original))), original)

    def test_log_trimming_matches_exact_utf8_budget(self):
        # A one-character overrun can grow when replaced with the marker.
        marker = "\n... (trimmed)"
        for sample in ('"\\\n\t\r\x00', "中文🚀e\u0301", "ascii"):
            with self.subTest(sample=sample):
                head = (sample * 800)[:800]
                diff = (sample * 2000)[:2000]
                state = snapshot([
                    {"kind": "command", "output": head},
                    {"kind": "command", "output": head + "x"},
                    {"kind": "command", "output": head + sample * 300},
                    {"kind": "file_change", "changes": [
                        {"diff": diff}, {"diff": diff + "x"}, {"diff": diff + sample * 300},
                    ]},
                ])
                expected = snapshot([
                    {"kind": "command", "output": head},
                    {"kind": "command", "output": head + marker},
                    {"kind": "command", "output": head + marker},
                    {"kind": "file_change", "changes": [
                        {"diff": diff}, {"diff": diff + marker}, {"diff": diff + marker},
                    ]},
                ])
                budget = len(wire(expected))
                fitted = state_payload._fit_state(copy.deepcopy(state), budget)
                self.assertEqual(wire(fitted), wire(expected))
                smaller = state_payload._fit_state(state, budget - 1)
                self.assertLessEqual(len(wire(smaller)), budget - 1)
                self.assertGreater(smaller["sessions"][0]["turns"][0]["omitted_events"], 0)

    def test_over_budget_history_and_text_pages_restore_original_data(self):
        events = [{"kind": "command", "output": str(i) + "日志\n" * 500} for i in range(90)]
        fields = {"prompt": "请检查🚀" * 2000, "final_message": '回复\n"\\' * 2000}
        state = snapshot(events, **fields)
        budget = 48_000
        fitted = state_payload._fit_state(copy.deepcopy(state), budget, "s", "d")
        self.assertLessEqual(len(wire(fitted)), budget)
        turn = fitted["sessions"][0]["turns"][0]
        before = turn["omitted_events"]
        self.assertEqual(before + len(turn["events"]), len(events))
        while before:
            page = state_payload.event_page(state, "s", "t", before, budget)
            self.assertEqual(page["end"], before)
            self.assertLess(page["start"], before)
            self.assertEqual(page["events"], events[page["start"]:before])
            before = page["start"]
        for field, original in fields.items():
            revision = turn[field + "_revision"]
            text = turn[field]
            while len(text) < len(original):
                page = state_payload.turn_text_page(state, "s", "t", "d", field, revision, len(text), 12_000)
                self.assertTrue(page["text"])
                text += page["text"]
                self.assertEqual(page["next"], len(text) if len(text) < len(original) else None)
            self.assertEqual(text, original)


if __name__ == "__main__":
    unittest.main()
