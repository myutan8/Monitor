"""Regression tests for the opt-in low-memory stdio MCP server."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugin"


def _dump(kind):
    code = r"""
import os, sys, json, asyncio, tempfile
os.environ['CODEX_HOME'] = tempfile.mkdtemp(prefix='monitor-lite-test-')
sys.path.insert(0, os.getcwd())
import server
if os.environ.get('ANTIGRAVITY_MONITOR_LOW_MEMORY') == '1':
    tools = server.mcp._tool_list()['tools']
    resources = server.mcp._resource_list()['resources']
else:
    tools = [t.model_dump(by_alias=True, exclude_none=True) for t in asyncio.run(server.mcp.list_tools())]
    resources = [r.model_dump(by_alias=True, exclude_none=True) for r in asyncio.run(server.mcp.list_resources())]
print(json.dumps({'tools': tools, 'resources': resources}, ensure_ascii=False, sort_keys=True))
"""
    env = os.environ.copy()
    env["ANTIGRAVITY_MONITOR_DISABLE_RETRY_SCHEDULER"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if kind == "lite":
        env["ANTIGRAVITY_MONITOR_LOW_MEMORY"] = "1"
    else:
        env.pop("ANTIGRAVITY_MONITOR_LOW_MEMORY", None)
    result = subprocess.run([sys.executable, "-B", "-c", code], cwd=str(PLUGIN), env=env,
                            capture_output=True, text=True, encoding="utf-8", timeout=60)
    if result.returncode != 0:
        raise AssertionError(result.stderr[-2000:])
    return json.loads(result.stdout)


class LiteMCPTests(unittest.TestCase):
    def test_lite_schemas_match_the_sdk_for_all_tools_and_resources(self):
        sdk = _dump("sdk")
        lite = _dump("lite")
        self.assertEqual(len(sdk["tools"]), 51)
        self.assertEqual(len(lite["tools"]), 51)
        self.assertEqual(sdk, lite)

    def test_lite_stdio_handshake_and_tool_call(self):
        env = os.environ.copy()
        env["CODEX_HOME"] = tempfile.mkdtemp(prefix="monitor-lite-stdio-")
        env["ANTIGRAVITY_MONITOR_DISABLE_RETRY_SCHEDULER"] = "1"
        env["ANTIGRAVITY_MONITOR_LOW_MEMORY"] = "1"
        env["ANTIGRAVITY_MONITOR_FOLLOWUP_MODE"] = "timer"
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.Popen([sys.executable, "-B", "server.py"], cwd=str(PLUGIN), env=env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True, encoding="utf-8")
        try:
            def send(message):
                proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
                proc.stdin.flush()

            def receive():
                line = proc.stdout.readline()
                self.assertTrue(line, "server closed stdout")
                return json.loads(line)

            send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                             "clientInfo": {"name": "test", "version": "1"}}})
            init = receive()["result"]
            self.assertEqual(init["protocolVersion"], "2025-06-18")
            self.assertEqual(init["serverInfo"]["name"], "antigravity-codex-monitor")
            self.assertIn("tools", init["capabilities"])
            send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
            send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            tools = receive()["result"]["tools"]
            self.assertEqual(len(tools), 51)
            send({"jsonrpc": "2.0", "id": 3, "method": "resources/list", "params": {}})
            resources = receive()["result"]["resources"]
            self.assertEqual(resources[0]["uri"], "ui://antigravity-codex-monitor/app.html")
            send({"jsonrpc": "2.0", "id": 4, "method": "resources/read",
                  "params": {"uri": "ui://antigravity-codex-monitor/app.html"}})
            content = receive()["result"]["contents"][0]
            self.assertEqual(content["mimeType"], "text/html;profile=mcp-app")
            self.assertEqual(len(content["text"]), len((PLUGIN / "ui" / "app.html").read_text(encoding="utf-8")))
            send({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                  "params": {"name": "get_approval_policy", "arguments": {"conversation_id": "lite-test"}}})
            result = receive()["result"]
            self.assertFalse(result.get("isError"))
            self.assertEqual(result["structuredContent"]["conversation_id"], "lite-test")
            self.assertIn("ask_all", result["structuredContent"]["modes"])
            send({"jsonrpc": "2.0", "id": 6, "method": "ping", "params": {}})
            self.assertEqual(receive()["result"], {})
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass
            try:
                proc.stdout.close()
            except Exception:
                pass
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    unittest.main()
