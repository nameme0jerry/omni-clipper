"""OmniClipper: Cross-platform (macOS & Windows) agent-native content clipper (CLI + MCP + Skill)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

__version__ = "0.2.0"
__all__ = ["__version__", "ensure_runtime_path"]


def ensure_runtime_path() -> None:
    """
    Ensure standard user and package-manager binary locations on both macOS/Linux and Windows
    are present on `PATH` when spawned by GUI Agent apps (DeepSeek Harness, WorkBuddy,
    Claude Desktop, Cursor, Antigravity) that inherit minimal desktop environments.
    """
    home = Path.home()
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA", "")
        localappdata = os.environ.get("LOCALAPPDATA", "")
        programdata = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
        extra_dirs = [
            str(home / ".local" / "bin"),
            str(Path(sys.executable).resolve().parent),
            str(Path(sys.executable).resolve().parent / "Scripts"),
        ]
        if appdata:
            extra_dirs.append(str(Path(appdata) / "npm"))
            extra_dirs.append(str(Path(appdata) / "Python" / "Scripts"))
        if localappdata:
            extra_dirs.append(str(Path(localappdata) / "Microsoft" / "WinGet" / "Links"))
            extra_dirs.append(str(Path(localappdata) / "Programs" / "Python" / "Launcher"))
        extra_dirs.append(str(home / "scoop" / "shims"))
        extra_dirs.append(str(Path(programdata) / "chocolatey" / "bin"))
    else:
        extra_dirs = [
            str(home / ".local" / "bin"),
            "/opt/homebrew/bin",
            "/usr/local/bin",
        ]

    current = os.environ.get("PATH", "")
    parts = [p for p in current.split(os.pathsep) if p]
    norm_existing = {os.path.normcase(os.path.normpath(p)) for p in parts}
    changed = False
    for d in extra_dirs:
        if not d:
            continue
        nd = os.path.normcase(os.path.normpath(d))
        if nd not in norm_existing and Path(d).is_dir():
            parts.append(d)
            norm_existing.add(nd)
            changed = True
    if changed:
        os.environ["PATH"] = os.pathsep.join(parts)


ensure_runtime_path()
