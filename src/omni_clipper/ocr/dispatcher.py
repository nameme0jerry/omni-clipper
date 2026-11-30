"""Cross-platform offline OCR dispatcher (macOS Apple Vision / Windows Media OCR -> RapidOCR -> Host Multimodal Agent)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List, Optional, Tuple

from ..config import get_clipper_home
from ..models import AssetItem


def _vision_source_path() -> Path:
    return Path(__file__).resolve().parent / "macos_vision.m"


def _windows_ocr_script_path() -> Path:
    return Path(__file__).resolve().parent / "windows_ocr.ps1"


def _find_windows_powershell() -> Optional[str]:
    """Locate Windows PowerShell 5.1 (`powershell.exe`), which provides native WinRT interop on Windows 10/11."""
    if sys.platform != "win32":
        return None
    sysroot = os.environ.get("SystemRoot", r"C:\Windows")
    default_ps = Path(sysroot) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if default_ps.is_file():
        return str(default_ps)
    return shutil.which("powershell.exe") or shutil.which("powershell")


def ensure_macos_vision_binary(home: Optional[Path] = None) -> Optional[str]:
    """Compile the tiny Objective-C Apple Vision OCR helper once and cache by source SHA-256."""
    if sys.platform != "darwin":
        return None
    clang = shutil.which("clang") or "/usr/bin/clang"
    if not Path(clang).is_file():
        return None
    src = _vision_source_path()
    if not src.is_file():
        return None
    digest = hashlib.sha256(src.read_bytes()).hexdigest()[:12]

    cache_dirs = [
        (home or get_clipper_home()) / "bin",
        Path(tempfile.gettempdir()) / "omni-clipper-bin",
    ]
    for cdir in cache_dirs:
        try:
            cdir.mkdir(parents=True, exist_ok=True)
            bin_path = cdir / f"vision-ocr-{digest}"
            if bin_path.is_file() and os.access(str(bin_path), os.X_OK):
                return str(bin_path)
            tmp_out = cdir / f".vision-ocr-{digest}.{os.getpid()}"
            res = subprocess.run(
                [
                    clang,
                    "-O2",
                    "-fobjc-arc",
                    str(src),
                    "-framework",
                    "Foundation",
                    "-framework",
                    "CoreGraphics",
                    "-framework",
                    "Vision",
                    "-framework",
                    "ImageIO",
                    "-o",
                    str(tmp_out),
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if res.returncode == 0 and tmp_out.is_file():
                os.chmod(str(tmp_out), 0o755)
                os.replace(str(tmp_out), str(bin_path))
                return str(bin_path)
        except OSError:
            continue
    return None


def probe_ocr_backend(home: Optional[Path] = None) -> Tuple[str, str]:
    """Return `(backend_id, human_description)` available on the current machine."""
    if sys.platform == "darwin":
        bin_path = ensure_macos_vision_binary(home)
        if bin_path:
            return "macos_vision", f"Apple Vision native offline OCR ({bin_path})"
    elif sys.platform == "win32":
        ps_bin = _find_windows_powershell()
        ps_script = _windows_ocr_script_path()
        if ps_bin and ps_script.is_file():
            return "windows_media_ocr", f"Windows Media OCR native WinRT offline ({ps_bin})"

    try:
        import rapidocr_onnxruntime  # type: ignore  # noqa: F401

        return "rapidocr", "RapidOCR (ONNX Runtime offline)"
    except ImportError:
        pass
    return "delegate_to_host_vision", "Host Agent multimodal vision fallback (zero extra install)"


def ocr_assets(assets: List[AssetItem], *, home: Optional[Path] = None) -> str:
    """
    Populate `asset.ocr_text` for image assets in-place across macOS, Windows, and Linux.
    Returns `"completed_local"` when local OCR succeeded, or `"delegate_to_host_vision"` when delegated.
    """
    valid = [a for a in assets if a.local_path and Path(a.local_path).is_file()]
    if not valid:
        return "not_applicable"

    # 1. macOS Native Apple Vision
    if sys.platform == "darwin":
        vision_bin = ensure_macos_vision_binary(home)
        if vision_bin:
            try:
                proc = subprocess.run(
                    [vision_bin, *[a.local_path for a in valid]],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=90,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    rows = json.loads(proc.stdout)
                    by_path = {r.get("path"): r for r in rows if isinstance(r, dict)}
                    succeeded_count = 0
                    for a in valid:
                        rec = by_path.get(a.local_path)
                        if rec and rec.get("ok"):
                            succeeded_count += 1
                            txt = str(rec.get("text") or "").strip()
                            if txt and txt != "无文字":
                                a.ocr_text = txt
                            a.ocr_engine = "macos_vision"
                    if succeeded_count > 0:
                        return "completed_local"
            except Exception:
                pass

    # 2. Windows 10/11 Native WinRT Windows.Media.Ocr
    elif sys.platform == "win32":
        ps_bin = _find_windows_powershell()
        ps_script = _windows_ocr_script_path()
        if ps_bin and ps_script.is_file():
            try:
                no_win_flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                proc = subprocess.run(
                    [
                        ps_bin,
                        "-NoProfile",
                        "-NonInteractive",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(ps_script),
                        *[a.local_path for a in valid],
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=90,
                    creationflags=no_win_flag,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    parsed = json.loads(proc.stdout.strip())
                    rows = [parsed] if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
                    by_path = {r.get("path"): r for r in rows if isinstance(r, dict)}
                    succeeded_count = 0
                    for a in valid:
                        rec = by_path.get(a.local_path)
                        if rec and rec.get("ok"):
                            succeeded_count += 1
                            txt = str(rec.get("text") or "").strip()
                            if txt:
                                a.ocr_text = txt
                            a.ocr_engine = "windows_media_ocr"
                    if succeeded_count > 0:
                        return "completed_local"
            except Exception:
                pass

    # 3. Cross-platform RapidOCR (ONNX Runtime) if installed
    try:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore

        engine = RapidOCR()
        for a in valid:
            result, _ = engine(a.local_path)
            if result:
                lines = [str(item[1]).strip() for item in result if len(item) >= 2 and str(item[1]).strip()]
                a.ocr_text = "\n".join(lines)
            a.ocr_engine = "rapidocr"
        return "completed_local"
    except Exception:
        pass

    # 4. Delegate to Host Multimodal AI Agent
    return "delegate_to_host_vision"
