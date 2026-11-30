"""User-scoped configuration management (~/.omni-clipper/config.json)."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, Optional


VALID_TARGETS = ("obsidian", "feishu", "both")
VALID_VIDEO_MODES = ("summary_and_transcript", "summary_only")


def get_clipper_home() -> Path:
    """Resolve ~/.omni-clipper (overridable via OMNI_CLIPPER_HOME for testing/isolation)."""
    env_home = os.environ.get("OMNI_CLIPPER_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".omni-clipper").resolve()


@dataclass
class ClipperConfig:
    """Persistent user preferences stored outside the open-source repository."""

    obsidian_root: str = ""
    assets_dirname: str = "_assets"
    default_target: str = "obsidian"  # "obsidian" | "feishu" | "both"
    default_video_mode: str = "summary_and_transcript"  # "summary_and_transcript" | "summary_only"
    default_whisper_model: str = "medium"
    default_whisper_backend: str = "auto"  # "auto" | "mlx" | "faster-whisper"
    feishu_default_space_id: str = ""
    feishu_default_parent_token: str = ""

    def resolved_obsidian_root(self) -> Optional[Path]:
        env_override = os.environ.get("OMNI_CLIPPER_OBSIDIAN_ROOT", "").strip()
        raw = env_override or self.obsidian_root.strip()
        if not raw:
            return None
        return Path(raw).expanduser()

    def validate(self) -> None:
        if self.default_target not in VALID_TARGETS:
            raise ValueError(f"default_target must be one of {VALID_TARGETS}, got {self.default_target!r}")
        if self.default_video_mode not in VALID_VIDEO_MODES:
            raise ValueError(f"default_video_mode must be one of {VALID_VIDEO_MODES}, got {self.default_video_mode!r}")
        if not self.assets_dirname or "/" in self.assets_dirname or "\\" in self.assets_dirname:
            raise ValueError("assets_dirname must be a single directory name (e.g. '_assets')")

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def config_path(home: Optional[Path] = None) -> Path:
    base = home or get_clipper_home()
    return base / "config.json"


def load_config(home: Optional[Path] = None) -> ClipperConfig:
    path = config_path(home)
    if not path.is_file():
        cfg = ClipperConfig()
    else:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        allowed = {k: v for k, v in raw.items() if k in ClipperConfig.__dataclass_fields__ and v is not None}
        cfg = ClipperConfig(**allowed)
    env_obs = os.environ.get("OMNI_CLIPPER_OBSIDIAN_ROOT", "").strip()
    if env_obs and not cfg.obsidian_root:
        cfg.obsidian_root = env_obs
    return cfg


def save_config(cfg: ClipperConfig, home: Optional[Path] = None) -> Path:
    cfg.validate()
    base = home or get_clipper_home()
    base.mkdir(parents=True, exist_ok=True)
    target = base / "config.json"
    fd, tmp_name = tempfile.mkstemp(prefix=".config.", suffix=".json", dir=str(base))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(cfg.to_dict(), fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp_name, target)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    return target


def infer_default_target(obsidian_root: str, feishu_ready: bool) -> str:
    """Pick a safe default_target so single-sink open-source users work out-of-the-box."""
    has_obsidian = bool(obsidian_root and obsidian_root.strip())
    if has_obsidian:
        return "obsidian"
    if feishu_ready:
        return "feishu"
    return "obsidian"
