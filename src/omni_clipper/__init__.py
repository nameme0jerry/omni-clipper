"""OmniClipper: Agent-native web, social, video, and podcast clipper (CLI + MCP + Skill)."""

from __future__ import annotations

import os
from pathlib import Path

__version__ = "0.1.0"
__all__ = ["__version__", "ensure_runtime_path"]


def ensure_runtime_path() -> None:
    """
    Ensure standard user/Homebrew binary locations (`~/.local/bin`, `/opt/homebrew/bin`, `/usr/local/bin`)
    are present on `PATH` when spawned by GUI Agent apps (DeepSeek Harness, WorkBuddy, Claude Desktop, Cursor)
    that inherit minimal launchd environments.
    """
    extra_dirs = [
        str(Path.home() / ".local" / "bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
    ]
    current = os.environ.get("PATH", "")
    parts = [p for p in current.split(os.pathsep) if p]
    changed = False
    for d in extra_dirs:
        if d not in parts and Path(d).is_dir():
            parts.append(d)
            changed = True
    if changed:
        os.environ["PATH"] = os.pathsep.join(parts)


ensure_runtime_path()
