import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
UI = ROOT / "plugin" / "ui"


class UiAssetTests(unittest.TestCase):
    def test_new_panel_markers(self):
        html = (UI / "app.html").read_text(encoding="utf-8")
        self.assertIn("<html", html.lower())
        for marker in (
            'data-ui="monitor-next"',
            'id="app"',
            'id="feed"',
            'id="composerInput"',
            'id="modelChip"',
            'id="speedChip"',
            'id="teamChip"',
            'id="toolboxToggle"',
            'id="drawerBody"',
            "function markdownToHtml",
            "async function connectBridge",
            "get_codex_state",
        ):
            self.assertIn(marker, html)
        self.assertNotIn("__ICON_", html)
        self.assertNotIn("monitor-reply-persist-script", html)

    def test_classic_fallback_preserved(self):
        classic = UI / "app-classic.html"
        self.assertTrue(classic.is_file())
        text = classic.read_text(encoding="utf-8")
        self.assertGreater(len(text.encode("utf-8")), 1_000_000)
        self.assertIn("monitor-reply-persist-script", text)

    def test_template_exists_and_matches_generated_icons(self):
        template = (UI / "app-template.html").read_text(encoding="utf-8")
        for placeholder in ("__ICON_MONITOR__", "__ICON_CODEX__", "__ICON_DSH__", "__ICON_GPT__"):
            self.assertIn(placeholder, template)
        generated = (UI / "app.html").read_text(encoding="utf-8")
        self.assertIn("data:image/png;base64,", generated)
        self.assertIn("data:image/svg+xml;base64,", generated)


if __name__ == "__main__":
    unittest.main()
