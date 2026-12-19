"""Lock the local release's tool surface independently of installer compatibility checks."""
import asyncio
from pathlib import Path
import sys
import unittest


PLUGIN = Path(__file__).resolve().parents[1] / "plugin"
if str(PLUGIN) not in sys.path:
    sys.path.insert(0, str(PLUGIN))

# These are the expected names, not a list generated from the implementation.
AGENT_TOOLS = {
    "open_codex_monitor", "list_codex_threads", "continue_monitor_dispatch",
    "steer_monitor_dispatch", "reply_to_monitor_question", "get_dispatch_status",
    "queue_codex_desktop_reply", "cancel_monitor_dispatch", "list_dsh_sessions",
    "read_dsh_session", "list_dsh_workspaces", "manage_dsh_workspace",
    "list_dsh_models", "list_codex_models", "set_monitor_executor",
}

PANEL_ONLY = {
    "approve_dsh_action", "get_codex_state", "get_model_diagnostics", "probe_codex_model",
    "set_monitor_language", "check_monitor_update", "manage_codex_cli_update",
    "install_monitor_update", "dismiss_monitor_upgrade", "compact_codex_context",
    "compact_dsh_context", "export_monitor_logs", "organize_dsh_history",
    "copy_dsh_project_memory", "control_dsh_goal", "delete_monitor_chat",
    "get_monitor_events", "get_monitor_text", "set_codex_model_policy", "set_default_codex_model",
    "save_codex_model_settings", "save_dsh_model_settings", "save_new_chat_models",
    "save_global_defaults", "save_workspace_mode", "save_write_sandbox",
    "set_next_codex_effort", "set_codex_dispatch_speed", "cancel_pending_dispatch",
    "confirm_monitor_dispatch", "get_approval_policy", "save_approval_policy",
    "get_retry_queue", "retry_monitor_dispatch", "abandon_monitor_dispatch",
    "release_thread_lease", "set_dispatch_gate", "clear_project_records",
}


class McpContractTests(unittest.TestCase):
    def test_registered_names_and_panel_visibility(self):
        # List registrations in-process without starting a transport or calling any tool.
        from server import mcp

        tools = asyncio.run(mcp.list_tools())
        self.assertEqual(len(tools), 53)
        self.assertCountEqual([tool.name for tool in tools], AGENT_TOOLS | PANEL_ONLY)
        app_only = {tool.name for tool in tools
                    if (tool.meta or {}).get("ui", {}).get("visibility") == ["app"]}
        self.assertEqual(app_only, PANEL_ONLY)
