"""Cross-platform (macOS, Windows & Linux) environment, hardware acceleration, and 5-sink diagnostics."""

from __future__ import annotations

import importlib.util
import os
import platform as py_platform
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from .agent_installer import resolve_server_launch_command
from .browser_profile import find_system_chrome, list_profile_statuses
from .config import SINK_LABELS, config_path, get_clipper_home, load_config
from .ocr.dispatcher import probe_ocr_backend
from .sinks import (
    check_dingtalk_status,
    check_feishu_status,
    check_notion_status,
    check_wecom_status,
)


def _has_module(mod_name: str) -> bool:
    try:
        return importlib.util.find_spec(mod_name) is not None
    except Exception:
        return False


def _find_mlx_whisper() -> Optional[str]:
    if _has_module("mlx_whisper"):
        return f"python:{sys.executable}"
    which_mlx = shutil.which("mlx_whisper")
    if which_mlx:
        return which_mlx
    uv_tool_bin = Path.home() / ".local" / "share" / "uv" / "tools" / "mlx-whisper" / "bin" / "mlx_whisper"
    if uv_tool_bin.is_file():
        return str(uv_tool_bin)
    local_bin = Path.home() / ".local" / "bin" / "mlx_whisper"
    if local_bin.is_file():
        return str(local_bin)
    return None


def _probe_cuda_devices() -> int:
    try:
        import ctranslate2  # type: ignore

        return int(ctranslate2.get_cuda_device_count())
    except Exception:
        return 0


def run_doctor(*, home: Optional[Path] = None) -> Dict[str, Any]:
    """Inspect runtime readiness across dependencies, hardware engines, profiles, and all 5 knowledge bases."""
    base_home = home or get_clipper_home()
    cfg = load_config(base_home)

    is_apple_silicon = sys.platform == "darwin" and py_platform.machine().lower() in ("arm64", "aarch64")
    mlx_loc = _find_mlx_whisper() if is_apple_silicon else None
    has_faster_whisper = _has_module("faster_whisper")
    cuda_devices = _probe_cuda_devices() if has_faster_whisper else 0
    ocr_id, ocr_desc = probe_ocr_backend(base_home)

    yt_dlp_bin = shutil.which("yt-dlp") or ("python-module:yt_dlp" if _has_module("yt_dlp") else None)
    ffmpeg_bin = shutil.which("ffmpeg")
    ffprobe_bin = shutil.which("ffprobe")
    bili_bin = shutil.which("bili")

    pw_installed = _has_module("playwright")
    chrome_bin = find_system_chrome()

    # 1. Obsidian readiness
    obs_root = cfg.resolved_obsidian_root()
    if obs_root is None:
        obsidian_status: Dict[str, Any] = {
            "configured": False,
            "path": None,
            "exists": False,
            "writable": False,
        }
    else:
        exp = obs_root.expanduser()
        exists = exp.is_dir()
        probe_dir = exp if exists else exp.parent
        writable = os.access(str(probe_dir), os.W_OK) if probe_dir.exists() else False
        obsidian_status = {
            "configured": True,
            "path": str(exp),
            "exists": exists,
            "writable": writable,
        }

    # 2..5. Cloud document sinks
    feishu_status = check_feishu_status()
    notion_status = check_notion_status(cfg)
    wecom_status = check_wecom_status(cfg)
    dingtalk_status = check_dingtalk_status(cfg)

    profiles = list_profile_statuses(base_home)
    launch_cmd, launch_args, launch_env = resolve_server_launch_command()

    any_sink_ready = bool(
        obsidian_status["configured"]
        or feishu_status.get("authenticated")
        or notion_status.get("authenticated")
        or wecom_status.get("authenticated")
        or dingtalk_status.get("authenticated")
    )

    recommendations = []
    if not mlx_loc and not has_faster_whisper:
        recommendations.append("未检测到本地 Whisper 转写后端，建议安装 faster-whisper（`pip install faster-whisper`）。")
    if is_apple_silicon and not mlx_loc and has_faster_whisper:
        recommendations.append("当前使用 faster-whisper（CPU）；macOS Apple Silicon 如需开启 GPU 加速可执行：`uv tool install mlx-whisper`。")
    if not ffmpeg_bin:
        hint = "winget install Gyan.FFmpeg" if sys.platform == "win32" else "brew install ffmpeg"
        recommendations.append(f"建议安装 ffmpeg（`{hint}`）以确保音视频处理与时长核验稳定运行。")
    if not any_sink_ready:
        recommendations.append(
            "尚未配置任何归档目标：运行 `omni-clipper init` 可自由选择配置 Obsidian、飞书文档、Notion、企业微信文档或钉钉文档。"
        )

    ready = bool((mlx_loc or has_faster_whisper or yt_dlp_bin) and any_sink_ready)

    return {
        "ok": True,
        "ready": ready,
        "supported_sinks": SINK_LABELS,
        "system": {
            "os": sys.platform,
            "arch": py_platform.machine(),
            "apple_silicon": is_apple_silicon,
            "cuda_devices": cuda_devices,
            "python": sys.executable,
            "python_version": py_platform.python_version(),
        },
        "config": {
            "home": str(base_home),
            "config_file": str(config_path(base_home)),
            "default_target": cfg.default_target,
            "default_video_mode": cfg.default_video_mode,
            "default_whisper_model": cfg.default_whisper_model,
            "default_whisper_backend": cfg.default_whisper_backend,
        },
        "engines": {
            "ocr_backend": ocr_id,
            "ocr_description": ocr_desc,
            "mlx_whisper": mlx_loc,
            "faster_whisper": has_faster_whisper,
            "faster_whisper_device": "cuda" if cuda_devices > 0 else ("cpu" if has_faster_whisper else None),
            "yt_dlp": yt_dlp_bin,
            "ffmpeg": ffmpeg_bin,
            "ffprobe": ffprobe_bin,
            "bili_cli_optional": bili_bin,
            "playwright": pw_installed,
            "system_browser_fallback": chrome_bin,
        },
        "sinks": {
            "obsidian": obsidian_status,
            "feishu": feishu_status,
            "notion": notion_status,
            "wecom_doc": wecom_status,
            "dingtalk_doc": dingtalk_status,
        },
        "isolated_profiles": profiles,
        "mcp_launch": {
            "command": launch_cmd,
            "args": launch_args,
            "env": launch_env,
        },
        "recommendations": recommendations,
    }
