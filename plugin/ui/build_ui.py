"""Build plugin/ui/app.html from app-template.html and local icon assets."""
from __future__ import annotations

import base64
import pathlib

UI = pathlib.Path(__file__).resolve().parent
ICONS = {
    "__ICON_MONITOR__": "monitor-icon-redrawn.svg",
    "__ICON_CODEX__": "codex-official.png",
    "__ICON_DSH__": "deepseek-official.png",
    "__ICON_GPT__": "gpt-official.png",
}


def data_uri(name: str) -> str:
    body = (UI / "icons" / name).read_bytes()
    mime = "image/svg+xml" if name.endswith(".svg") else "image/png"
    return f"data:{mime};base64,{base64.b64encode(body).decode('ascii')}"


def build() -> pathlib.Path:
    template = (UI / "app-template.html").read_text(encoding="utf-8")
    for marker, name in ICONS.items():
        if marker not in template:
            raise SystemExit(f"Template marker missing: {marker}")
        template = template.replace(marker, data_uri(name))
    if "__ICON_" in template:
        raise SystemExit("Unresolved icon placeholder in template")
    target = UI / "app.html"
    target.write_text(template, encoding="utf-8", newline="\n")
    return target


if __name__ == "__main__":
    output = build()
    print(f"Built {output} ({output.stat().st_size} bytes)")
