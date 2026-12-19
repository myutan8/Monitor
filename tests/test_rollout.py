import io
import json
import pathlib
import sys
import tempfile
import unittest
from collections import OrderedDict
from unittest import mock


PLUGIN = pathlib.Path(__file__).resolve().parents[1] / "plugin"
if str(PLUGIN) not in sys.path:
    sys.path.insert(0, str(PLUGIN))

import dashboard_server as dashboard


class RolloutTests(unittest.TestCase):
    def test_summary_matches_original_quoted_markers(self):
        kinds = (
            "turn_context", "task_started", "task_complete", "turn_aborted",
            "thread_settings_applied", "UserMessage", "AgentMessage", "session_meta",
            "user_message", "agent_message", "message", "token_count",
            "compacted", "context_compacted", "ContextCompaction", "contextCompaction",
        )
        for padding in (b"", b"x" * 4096, b'"a",' * 512, "日志🚀".encode() * 160):
            rows = [b"\xff" + padding + json.dumps(kind).encode() + b"\xf0\r\n" for kind in kinds]
            rows += [padding + tag for tag in (b'message', b'"Message"', b'"message_extra"',
                                               b'\\"message\\"', b'"mes\xffsage"', b'"message')]
            decoded = [line.decode("utf-8", errors="replace") for line in rows]
            self.assertEqual(list(dashboard.rollout_lines(rows, True)), decoded[:len(kinds)])
            self.assertEqual(list(dashboard.rollout_lines(rows, False)), decoded)

    def test_summary_skips_decoding_large_unrelated_lines(self):
        class Unrelated(bytes):
            def decode(self, *args, **kwargs):
                raise AssertionError("unrelated output decoded")

        raw = Unrelated(b'{"type":"response_item","output":"' + b"x" * 65536 + b'"}\n')
        self.assertEqual(list(dashboard.rollout_lines([raw], True)), [])

    def test_summary_checkpoint_accounts_for_filtered_lines(self):
        def record(kind, **fields):
            return json.dumps({"type": "event_msg", "payload": {"type": kind, **fields}}).encode() + b"\n"

        prefix = record("task_started", turn_id="t") + record("ignored", output="x" * 8192)
        suffix = record("task_complete", turn_id="t", last_agent_message="完成" * 1000)
        first = dashboard._parse_rollout("test", io.BytesIO(prefix), summary_only=True, reusable=True)
        self.assertEqual(first.checkpoint.offset, len(prefix))
        stream = io.BytesIO(prefix + suffix)
        stream.seek(first.checkpoint.offset)
        resumed = dashboard._parse_rollout("test", stream, summary_only=True, checkpoint=first.checkpoint, reusable=True)
        whole = dashboard._parse_rollout("test", io.BytesIO(prefix + suffix), summary_only=True, reusable=True)
        self.assertEqual(resumed, whole)
        self.assertEqual(resumed.checkpoint, whole.checkpoint)
        self.assertEqual(resumed[0]["final_message"], "完成" * 1000)

    def test_cached_preview_preserves_full_events_without_decoding_them_twice(self):
        output, diff = "输出🚀" * 900, "-old\n+new\n" * 600
        items = [
            {"type": "CommandExecution", "id": "cmd", "command": "echo", "aggregated_output": output},
            {"type": "FileChange", "changes": {"a.txt": {"type": "edit", "unified_diff": diff}}},
            {"type": "AgentMessage", "phase": "commentary", "content": [{"text": "keep me"}]},
        ]
        payloads = [{"type": "item_completed", "turn_id": "t", "item": item} for item in items]
        payloads.append({"type": "task_complete", "turn_id": "t", "last_agent_message": "done"})
        lines = [json.dumps({"type": "event_msg", "payload": item}) + "\n" for item in payloads]
        with tempfile.TemporaryDirectory() as root, \
                mock.patch.object(dashboard, "_rollout_cache", OrderedDict()) as cache, \
                mock.patch.object(dashboard, "_rollout_cache_size", 0):
            path = pathlib.Path(root) / "rollout-test.jsonl"
            path.write_text("".join(lines), encoding="utf-8")
            with mock.patch.object(dashboard.json, "loads", wraps=json.loads) as loads:
                full = dashboard.parse_rollout(path)
            entry = next(iter(cache.values()))
            self.assertFalse(any(call.args[0] == entry.data for call in loads.call_args_list))
            self.assertEqual(full[0]["events"][0]["output"], output)
            self.assertEqual(full[0]["events"][1]["changes"][0]["diff"], diff)
            expected, quota = json.loads(entry.data)
            self.assertEqual(expected, full)
            expected[0]["events"][0]["output"] = ""
            expected[0]["events"][1]["changes"][0]["diff"] = ""
            self.assertEqual(entry.preview, json.dumps([expected, quota], separators=(",", ":")).encode("ascii"))
            preview = dashboard.parse_rollout(path, preview=True)
            self.assertTrue(preview.preview)
            self.assertEqual(preview, expected)
            preview[0]["events"].clear()
            self.assertEqual(dashboard.parse_rollout(path), full)
            self.assertEqual(dashboard.parse_rollout(path, preview=True), expected)

    def test_repeated_file_changes_keep_the_first_file_identity(self):
        def record(changes):
            return json.dumps({
                "type": "event_msg",
                "payload": {"type": "item_completed", "turn_id": "t",
                            "item": {"type": "FileChange", "changes": changes}},
            }) + "\n"

        raw = record({"src/main.py": {"type": "edit", "unified_diff": "-old\n+one"}})
        raw += record({"src/main.py": {"type": "delete", "unified_diff": "-old\n+two"}})
        raw += json.dumps({"type": "event_msg", "payload": {
            "type": "task_complete", "turn_id": "t", "last_agent_message": "done",
        }}) + "\n"
        rows = dashboard._parse_rollout("repeat-files", io.BytesIO(raw.encode("utf-8")),
                                        summary_only=False, reusable=False)
        self.assertEqual(rows[0]["files"], [{"path": "src/main.py", "kind": "delete"}])
        self.assertEqual(len(rows[0]["events"]), 2)
        self.assertEqual(rows[0]["events"][0]["changes"][0]["diff"], "-old\n+one")
        self.assertEqual(rows[0]["events"][1]["changes"][0]["diff"], "-old\n+two")


if __name__ == "__main__":
    unittest.main()
