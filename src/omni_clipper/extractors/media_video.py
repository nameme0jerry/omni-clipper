"""High-fidelity video & audio extractor + subtitle fast-path + Apple Silicon MLX / faster-whisper engine."""

from __future__ import annotations

from contextlib import nullcontext
import datetime as dt
import html
import importlib.util
import json
import os
import platform as py_platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from ..models import ClipperError, ExtractorResult, TranscriptPayload, TranscriptSegment
from ..staging import DEFAULT_DESKTOP_UA, download_assets_and_rewrite_markdown
from .douyin_player import capture_douyin_via_player, probe_media_audio_duration, resolve_douyin_short_url


YTDLP_ISOLATION_CANDIDATES = (
    "--no-plugin-dirs",
    "--no-js-runtimes",
    "--no-remote-components",
)
_YTDLP_ISOLATION_CACHE: Optional[List[str]] = None
_MLX_RUNNER_CACHE: Optional[Tuple[str, Optional[str]]] = None
_MLX_PROBED = False

MLX_MODEL_REPOS: Dict[str, str] = {
    "large-v3": "mlx-community/whisper-large-v3-mlx",
    "large-v3-turbo": "mlx-community/whisper-large-v3-turbo",
    "turbo": "mlx-community/whisper-large-v3-turbo",
    "medium": "mlx-community/whisper-medium-mlx",
    "small": "mlx-community/whisper-small-mlx",
    "base": "mlx-community/whisper-base-mlx",
    "tiny": "mlx-community/whisper-tiny-mlx",
}


def _ensure_tool_path() -> None:
    os.environ.setdefault("PATH", "")
    parts = os.environ["PATH"].split(os.pathsep)
    extras = [
        str(Path.home() / ".local" / "bin"),
        "/opt/homebrew/bin",
        "/opt/homebrew/sbin",
        "/usr/local/bin",
        "/Library/Frameworks/Python.framework/Versions/3.9/bin",
    ]
    for p in reversed(extras):
        if p and p not in parts and os.path.isdir(p):
            parts.insert(0, p)
    os.environ["PATH"] = os.pathsep.join(parts)


_ensure_tool_path()


def _ytdlp_cmd_prefix() -> Optional[List[str]]:
    _ensure_tool_path()
    bin_path = shutil.which("yt-dlp")
    if bin_path:
        return [bin_path]
    if importlib.util.find_spec("yt_dlp") is not None:
        return [sys.executable, "-m", "yt_dlp"]
    return None


def find_ytdlp() -> Optional[str]:
    _ensure_tool_path()
    bin_path = shutil.which("yt-dlp")
    if bin_path:
        return bin_path
    if importlib.util.find_spec("yt_dlp") is not None:
        return f"{sys.executable} -m yt_dlp"
    return None


def progress(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def _run_quiet(cmd: List[str], timeout: int = 120) -> Optional[str]:
    try:
        no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=no_win,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except Exception:
        pass
    return None


def ytdlp_isolation_args() -> List[str]:
    """Dynamically probe supported execution-isolation flags on the installed yt-dlp version."""
    global _YTDLP_ISOLATION_CACHE
    if _YTDLP_ISOLATION_CACHE is not None:
        return list(_YTDLP_ISOLATION_CACHE)
    prefix = _ytdlp_cmd_prefix()
    if not prefix:
        _YTDLP_ISOLATION_CACHE = []
        return []
    help_text = _run_quiet([*prefix, "--help"], timeout=15) or ""
    supported = [
        flag
        for flag in YTDLP_ISOLATION_CANDIDATES
        if re.search(rf"(?m)^\s*(?:-\S+,\s*)?{re.escape(flag)}(?:[\s,=]|$)", help_text)
    ]
    _YTDLP_ISOLATION_CACHE = supported
    return list(supported)


def normalize_subtitle_lang(lang: Optional[str], sample_text: str = "") -> Optional[str]:
    """Normalize tags like Bilibili `ai-zh` into canonical ISO language prefixes."""
    raw = (lang or "").strip()
    lowered = raw.lower()
    if lowered.startswith("ai-"):
        raw = raw[3:]
        lowered = raw.lower()
    if not lowered or lowered == "auto":
        if re.search(r"[\u4e00-\u9fff]", sample_text):
            return "zh"
        return None
    return raw


def parse_timed_text(content: str) -> List[TranscriptSegment]:
    """Parse VTT or SRT subtitle text into timed `TranscriptSegment` items with rolling-cue dedup."""
    def _to_sec(ts: str) -> float:
        ts = ts.replace(",", ".")
        parts = ts.split(":")
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        if len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
        return float(parts[0])

    clean = (content or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    segments: List[TranscriptSegment] = []
    for block in re.split(r"\n\n+", clean.strip()):
        lines = [ln.strip() for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        if lines[0].startswith("WEBVTT"):
            lines = lines[1:]
            if not lines:
                continue
        if lines and lines[0].isdigit():
            lines = lines[1:]
        ts_idx = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if ts_idx is None:
            continue
        m = re.match(r"(\d+[:.,\d]+)\s*-->\s*(\d+[:.,\d]+)", lines[ts_idx])
        if not m:
            continue
        start = _to_sec(m.group(1))
        end = _to_sec(m.group(2))
        text = " ".join(
            html.unescape(re.sub(r"<[^>]+>", "", t)).strip() for t in lines[ts_idx + 1 :]
        ).strip()
        if not text:
            continue
        if segments and text == segments[-1].text and start <= segments[-1].end + 0.5:
            segments[-1].end = round(max(segments[-1].end, end), 2)
            continue
        segments.append(TranscriptSegment(start=round(start, 2), end=round(max(start, end), 2), text=text))
    return segments


def _rank_subtitle_files(sub_dir: Path, preferred_lang: Optional[str] = None) -> List[Path]:
    priorities = [
        preferred_lang,
        "zh-cn",
        "zh-hans",
        "zh",
        "ai-zh",
        "zh-hant",
        "zh-hk",
        "zh-tw",
        "en",
        "en-us",
        "en-gb",
        "ai-en",
        "ja",
        "ko",
    ]
    prio_clean = [p.lower() for p in priorities if p]

    def _rank(p: Path) -> Tuple[int, str]:
        parts = p.name.rsplit(".", 2)
        lang = parts[-2].lower() if len(parts) == 3 else ""
        try:
            pos = prio_clean.index(lang)
        except ValueError:
            pos = len(prio_clean)
        return pos, p.name

    cands = [
        p
        for p in sub_dir.iterdir()
        if p.is_file() and p.suffix.lower() in (".vtt", ".srt") and "danmaku" not in p.name.lower()
    ]
    return sorted(cands, key=_rank)


def try_subtitles_ytdlp(
    url: str,
    work_dir: Path,
    *,
    language: Optional[str] = None,
    include_auto: bool = True,
) -> Optional[TranscriptPayload]:
    prefix = _ytdlp_cmd_prefix()
    if not prefix:
        return None
    sub_dir = Path(tempfile.mkdtemp(prefix="subs_", dir=str(work_dir)))
    langs = list(
        dict.fromkeys(
            x
            for x in [
                language,
                "zh-CN",
                "zh-Hans",
                "zh",
                "ai-zh",
                "zh-Hant",
                "zh-HK",
                "zh-TW",
                "en",
                "en-US",
                "en-GB",
                "ai-en",
                "ja",
                "ko",
            ]
            if x
        )
    )
    flags = ("--write-subs", "--write-auto-subs") if include_auto else ("--write-subs",)
    iso = ytdlp_isolation_args()

    for flag in flags:
        cmd = [
            *prefix,
            *iso,
            flag,
            "--sub-langs",
            ",".join(langs),
            "--sub-format",
            "vtt/srt",
            "--skip-download",
            "--no-playlist",
            "--quiet",
            "--no-warnings",
            "-o",
            str(sub_dir / "%(id)s"),
            url,
        ]
        _run_quiet(cmd, timeout=90)
        for sp in _rank_subtitle_files(sub_dir, language):
            segs = parse_timed_text(sp.read_text(encoding="utf-8", errors="replace"))
            if not segs:
                continue
            parts = sp.name.rsplit(".", 2)
            raw_lang = parts[-2] if len(parts) == 3 else "auto"
            full_txt = "\n".join(s.text for s in segs)
            return TranscriptPayload(
                segments=segs,
                full_text=full_txt,
                language=normalize_subtitle_lang(raw_lang, full_txt),
                duration_sec=segs[-1].end,
                source_kind="subtitles",
            )
    return None


def _bilibili_page_num(*urls: Optional[str]) -> int:
    for u in urls:
        if not u:
            continue
        try:
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(u).query)
            p = (qs.get("p") or [None])[0]
            if p is not None and str(p).isdigit():
                return max(1, int(p))
        except Exception:
            continue
    return 1


def try_bilibili_subtitles(url: str, work_dir: Path, meta: Dict[str, Any]) -> Optional[TranscriptPayload]:
    """Try Bilibili CC/AI subtitles via yt-dlp first, then optional `bili` CLI for single-part videos."""
    sub = try_subtitles_ytdlp(url, work_dir, language=meta.get("language"), include_auto=False)
    if sub:
        return sub

    page_num = _bilibili_page_num(url, meta.get("webpage_url"))
    bili_bin = shutil.which("bili")
    if not bili_bin or page_num > 1:
        return None

    m_bv = re.search(r"\b(BV[0-9A-Za-z]{10})\b", f"{url} {meta.get('id', '')} {meta.get('webpage_url', '')}")
    target = m_bv.group(1) if m_bv else url
    raw = _run_quiet([bili_bin, "video", target, "-st", "--subtitle-format", "srt", "--json"], timeout=45)
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except ValueError:
        return None
    body = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else payload
    if not isinstance(body, dict):
        return None

    vid = body.get("video") if isinstance(body.get("video"), dict) else {}
    if vid.get("title") and not meta.get("title"):
        meta["title"] = vid["title"]
    if vid.get("duration_seconds") and not meta.get("duration"):
        meta["duration"] = float(vid["duration_seconds"])
    owner = vid.get("owner") if isinstance(vid.get("owner"), dict) else {}
    if owner.get("name") and not meta.get("uploader"):
        meta["uploader"] = owner["name"]

    sub_obj = body.get("subtitle") if isinstance(body.get("subtitle"), dict) else {}
    if not sub_obj.get("available"):
        return None

    segs: List[TranscriptSegment] = []
    for item in sub_obj.get("items") or []:
        if not isinstance(item, dict):
            continue
        txt = html.unescape(re.sub(r"<[^>]+>", "", str(item.get("content") or ""))).strip()
        if not txt:
            continue
        s_t = round(float(item.get("from", 0.0) or 0.0), 2)
        e_t = round(float(item.get("to", s_t) or s_t), 2)
        if segs and segs[-1].text == txt and s_t <= segs[-1].end + 0.5:
            segs[-1].end = max(segs[-1].end, e_t)
            continue
        segs.append(TranscriptSegment(start=s_t, end=max(s_t, e_t), text=txt))

    if not segs and isinstance(sub_obj.get("text"), str) and "-->" in sub_obj["text"]:
        segs = parse_timed_text(sub_obj["text"])
    if not segs:
        return None

    full_txt = "\n".join(s.text for s in segs)
    return TranscriptPayload(
        segments=segs,
        full_text=full_txt,
        language=normalize_subtitle_lang(sub_obj.get("lan") or sub_obj.get("language"), full_txt),
        duration_sec=float(meta.get("duration") or segs[-1].end),
        source_kind="bili_cli",
    )


def is_apple_silicon() -> bool:
    return sys.platform == "darwin" and py_platform.machine() == "arm64"


def find_mlx_runner() -> Optional[Tuple[str, Optional[str]]]:
    """Detect `mlx_whisper` either in-process or in an isolated `uv tool` / Python 3.12+ environment."""
    global _MLX_RUNNER_CACHE, _MLX_PROBED
    if _MLX_PROBED:
        return _MLX_RUNNER_CACHE
    _MLX_PROBED = True
    if not is_apple_silicon():
        return None
    if importlib.util.find_spec("mlx_whisper") is not None:
        _MLX_RUNNER_CACHE = ("inproc", None)
        return _MLX_RUNNER_CACHE

    candidates: List[str] = []
    mlx_cli = shutil.which("mlx_whisper")
    if mlx_cli and os.path.isfile(mlx_cli):
        try:
            first = Path(mlx_cli).read_text(encoding="utf-8", errors="ignore").splitlines()[0].strip()
            if first.startswith("#!"):
                parts = first[2:].strip().split()
                if parts:
                    py_p = parts[-1] if os.path.basename(parts[0]) == "env" else parts[0]
                    if os.path.isfile(py_p):
                        candidates.append(py_p)
        except Exception:
            pass
    candidates.extend(
        [
            str(Path.home() / ".local" / "share" / "uv" / "tools" / "mlx-whisper" / "bin" / "python"),
            "/opt/homebrew/bin/python3",
            "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12",
        ]
    )
    seen = set()
    for py_bin in candidates:
        if not py_bin or py_bin in seen or not os.path.isfile(py_bin):
            continue
        seen.add(py_bin)
        if _run_quiet([py_bin, "-c", "import mlx_whisper"], timeout=8) is not None:
            _MLX_RUNNER_CACHE = ("subproc", py_bin)
            return _MLX_RUNNER_CACHE
    return None


_MLX_SUBPROC_SCRIPT = """
import json, sys, mlx_whisper
audio_path, repo, out_json = sys.argv[1], sys.argv[2], sys.argv[3]
res = mlx_whisper.transcribe(audio_path, path_or_hf_repo=repo, verbose=False)
rows = []
for s in res.get("segments") or []:
    t = str(s.get("text") or "").strip()
    if t:
        rows.append({"start": round(float(s.get("start", 0.0)), 2), "end": round(float(s.get("end", 0.0)), 2), "text": t})
with open(out_json, "w", encoding="utf-8") as f:
    json.dump({"language": res.get("language"), "segments": rows}, f, ensure_ascii=False)
"""


def _transcribe_with_mlx(
    audio_path: Path,
    model_size: str,
    runner: Tuple[str, Optional[str]],
    work_dir: Path,
) -> TranscriptPayload:
    mode, py_bin = runner
    repo = MLX_MODEL_REPOS.get(model_size, model_size if "/" in model_size else MLX_MODEL_REPOS["medium"])
    progress(f"[transcribe] mlx-whisper ({repo}) on Apple Silicon GPU")
    started = time.monotonic()

    if mode == "inproc":
        import mlx_whisper  # type: ignore

        raw = mlx_whisper.transcribe(str(audio_path), path_or_hf_repo=repo, verbose=False)
        segs = [
            TranscriptSegment(start=round(float(s.get("start", 0.0)), 2), end=round(float(s.get("end", 0.0)), 2), text=str(s.get("text") or "").strip())
            for s in (raw.get("segments") or [])
            if str(s.get("text") or "").strip()
        ]
        lang = raw.get("language")
    else:
        assert py_bin is not None
        out_json = work_dir / "mlx_out.json"
        proc = subprocess.run(
            [py_bin, "-c", _MLX_SUBPROC_SCRIPT, str(audio_path), repo, str(out_json)],
            capture_output=True,
            text=True,
            timeout=3600,
        )
        if proc.returncode != 0 or not out_json.is_file():
            raise RuntimeError(proc.stderr.strip()[-400:] or "mlx_whisper subprocess failed")
        loaded = json.loads(out_json.read_text(encoding="utf-8"))
        segs = [TranscriptSegment.from_dict(x) for x in loaded.get("segments") or []]
        lang = loaded.get("language")

    if not segs:
        raise RuntimeError("mlx_whisper returned an empty transcript")
    progress(f"[transcribe] mlx-whisper done; {len(segs)} segments in {time.monotonic() - started:.0f}s")
    full_txt = "\n".join(s.text for s in segs)
    return TranscriptPayload(
        segments=segs,
        full_text=full_txt,
        language=normalize_subtitle_lang(lang, full_txt),
        duration_sec=segs[-1].end,
        source_kind="mlx-whisper",
        model_size=model_size,
    )


def _find_faster_whisper_python() -> Optional[str]:
    """Find a Python interpreter on this machine that has `faster_whisper` installed."""
    if importlib.util.find_spec("faster_whisper") is not None:
        return None  # Current interpreter has it!
    for cand in (
        "/Library/Frameworks/Python.framework/Versions/3.9/bin/python3",
        str(Path.home() / ".local" / "share" / "uv" / "tools" / "faster-whisper" / "bin" / "python"),
        "/opt/homebrew/bin/python3",
    ):
        if os.path.isfile(cand) and _run_quiet([cand, "-c", "import faster_whisper"], timeout=8) is not None:
            return cand
    return None


_FW_SUBPROC_SCRIPT = """
import json, sys
from faster_whisper import WhisperModel
audio_path, size, out_json = sys.argv[1], sys.argv[2], sys.argv[3]
model = WhisperModel(size, device="cpu", compute_type="int8")
segments, info = model.transcribe(audio_path, beam_size=5, vad_filter=True)
rows = []
for seg in segments:
    t = seg.text.strip()
    if t:
        rows.append({"start": round(seg.start, 2), "end": round(seg.end, 2), "text": t})
with open(out_json, "w", encoding="utf-8") as f:
    json.dump({"language": info.language, "duration": round(info.duration or 0.0, 2), "segments": rows}, f, ensure_ascii=False)
"""


def transcribe_audio_file(
    audio_path: Path,
    *,
    work_dir: Path,
    model_size: str = "medium",
    backend: str = "auto",
    duration_hint: float = 0.0,
) -> Tuple[TranscriptPayload, List[str]]:
    """Transcribe local audio with Apple Silicon MLX priority and automatic `faster-whisper` fallback."""
    warnings: List[str] = []
    if backend in ("auto", "mlx"):
        mlx_runner = find_mlx_runner()
        if mlx_runner is not None:
            try:
                return _transcribe_with_mlx(audio_path, model_size, mlx_runner, work_dir), warnings
            except Exception as exc:
                if backend == "mlx":
                    raise ClipperError("mlx_transcribe_failed", f"mlx-whisper 转写失败: {exc}", platform="local_media") from exc
                warnings.append(f"mlx-whisper 执行异常，已自动回退 faster-whisper: {exc}")
        elif backend == "mlx":
            raise ClipperError(
                "mlx_missing",
                "当前环境未安装 mlx-whisper（或非 Apple Silicon）。",
                next_actions=["uv tool install --python 3.12 mlx-whisper"],
            )

    ext_py = _find_faster_whisper_python()
    if importlib.util.find_spec("faster_whisper") is None and ext_py is None:
        raise ClipperError(
            "whisper_missing",
            "未检测到 faster-whisper 或 mlx-whisper 本地语音转写引擎。",
            next_actions=[
                "pip install faster-whisper",
                "macOS Apple Silicon 推荐额外安装 GPU 加速：uv tool install --python 3.12 mlx-whisper",
            ],
        )

    model_order = ["large-v3", "medium", "small", "base", "tiny"]
    models_to_try = model_order[model_order.index(model_size) :] if model_size in model_order else [model_size]

    if ext_py is not None:
        out_json = work_dir / "fw_out.json"
        proc = subprocess.run(
            [ext_py, "-c", _FW_SUBPROC_SCRIPT, str(audio_path), models_to_try[0], str(out_json)],
            capture_output=True,
            text=True,
            timeout=3600,
        )
        if proc.returncode != 0 or not out_json.is_file():
            raise ClipperError("whisper_failed", f"faster-whisper 子进程转写失败: {proc.stderr[-300:]}")
        loaded = json.loads(out_json.read_text(encoding="utf-8"))
        segs = [TranscriptSegment.from_dict(x) for x in loaded.get("segments") or []]
        if not segs:
            raise ClipperError("empty_transcript", "Whisper 未识别到有效语音内容（可能为纯音乐或静音）。")
        full_txt = "\n".join(s.text for s in segs)
        return (
            TranscriptPayload(
                segments=segs,
                full_text=full_txt,
                language=normalize_subtitle_lang(loaded.get("language"), full_txt),
                duration_sec=float(loaded.get("duration") or duration_hint or segs[-1].end),
                source_kind="faster-whisper",
                model_size=models_to_try[0],
            ),
            warnings,
        )

    from faster_whisper import WhisperModel  # type: ignore

    partial_path = work_dir / "segments.partial.jsonl"
    for size in models_to_try:
        started = time.monotonic()
        state = ["loading model", 0, 0.0]
        stop_evt = threading.Event()

        def _heartbeat() -> None:
            while not stop_evt.wait(30):
                progress(
                    f"[transcribe] {state[0]}; {state[1]} segments; audio {state[2]:.0f}s; elapsed {time.monotonic() - started:.0f}s"
                )

        def _load_fw_model(model_name: str) -> Any:
            try:
                import ctranslate2  # type: ignore

                if ctranslate2.get_cuda_device_count() > 0:
                    return WhisperModel(model_name, device="cuda", compute_type="float16")
            except Exception:
                pass
            return WhisperModel(model_name, device="cpu", compute_type="int8")

        worker = threading.Thread(target=_heartbeat, daemon=True)
        worker.start()
        try:
            with partial_path.open("w", encoding="utf-8") as partial_fh:
                try:
                    model = _load_fw_model(size)
                except Exception:
                    model = WhisperModel(size, device="cpu", compute_type="int8")
                state[0] = "decoding"
                segments_iter, info = model.transcribe(str(audio_path), beam_size=5, vad_filter=True)
                rows: List[TranscriptSegment] = []
                for seg in segments_iter:
                    txt = seg.text.strip()
                    if not txt:
                        continue
                    item = TranscriptSegment(start=round(seg.start, 2), end=round(seg.end, 2), text=txt)
                    rows.append(item)
                    partial_fh.write(json.dumps(item.to_dict(), ensure_ascii=False) + "\n")
                    partial_fh.flush()
                    state[1] = len(rows)
                    state[2] = item.end
            if not rows:
                raise ClipperError("empty_transcript", "Whisper 未识别到有效语音段落（可能为纯背景音乐或静音视频）。")
            try:
                partial_path.unlink()
            except OSError:
                pass
            full_txt = "\n".join(r.text for r in rows)
            dur = round(float(info.duration or duration_hint or rows[-1].end), 2)
            return (
                TranscriptPayload(
                    segments=rows,
                    full_text=full_txt,
                    language=normalize_subtitle_lang(info.language, full_txt),
                    duration_sec=dur,
                    source_kind="faster-whisper",
                    model_size=size,
                ),
                warnings,
            )
        except Exception as exc:
            if isinstance(exc, ClipperError):
                raise
            is_oom = isinstance(exc, MemoryError) or any(
                k in str(exc).lower() for k in ("out of memory", "cannot allocate", "bad_alloc")
            )
            if not is_oom or size == models_to_try[-1]:
                raise ClipperError("whisper_failed", f"语音转写失败: {exc}") from exc
            warnings.append(f"模型 {size} 内存不足，自动降级重试")
        finally:
            stop_evt.set()
            worker.join(timeout=1.0)

    raise ClipperError("whisper_failed", "语音转写未能完成。")


def _ytdlp_metadata(url: str) -> Dict[str, Any]:
    prefix = _ytdlp_cmd_prefix()
    if not prefix:
        return {}
    raw = _run_quiet(
        [*prefix, *ytdlp_isolation_args(), "--dump-single-json", "--skip-download", "--no-playlist", "--quiet", "--no-warnings", url],
        timeout=60,
    )
    if not raw:
        return {}
    try:
        info = json.loads(raw)
        if isinstance(info, dict):
            return {
                k: info.get(k)
                for k in ("id", "title", "uploader", "channel", "duration", "language", "webpage_url", "upload_date", "thumbnail", "description")
                if info.get(k) is not None
            }
    except ValueError:
        pass
    return {}


def _download_audio_ytdlp(url: str, out_dir: Path, extra_args: Optional[List[str]] = None, timeout: int = 420) -> Optional[Path]:
    prefix = _ytdlp_cmd_prefix()
    if not prefix:
        raise ClipperError("ytdlp_missing", "未检测到 yt-dlp，无法下载在线视频音频。", next_actions=["pip install yt-dlp（或 macOS: brew install yt-dlp / Windows: winget install yt-dlp.yt-dlp）"])
    cmd = [
        *prefix,
        *ytdlp_isolation_args(),
        "-f",
        "bestaudio/best",
        "--no-playlist",
        "--write-info-json",
        "--quiet",
        "--no-warnings",
        "-o",
        str(out_dir / "%(id)s.%(ext)s"),
    ]
    if extra_args:
        cmd.extend(extra_args)
    cmd.append(url)
    no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, creationflags=no_win)
    for ext in (".m4a", ".webm", ".mp3", ".opus", ".ogg", ".aac", ".mp4", ".wav"):
        hits = list(out_dir.glob(f"*{ext}"))
        if hits and hits[0].stat().st_size > 1000:
            return hits[0]
    return None


def transcribe_remote_or_stream_video(
    url: str,
    *,
    job_dir: Path,
    referer: str = "",
    user_agent: str = DEFAULT_DESKTOP_UA,
    whisper_model: str = "medium",
    whisper_backend: str = "auto",
    expected_duration: Optional[float] = None,
) -> Tuple[TranscriptPayload, str, List[str]]:
    """Download direct stream (HTTP) or via yt-dlp, verify audio track, and transcribe locally."""
    warnings: List[str] = []
    media_file: Optional[Path] = None

    # Direct CDN media stream check
    parsed = urllib.parse.urlsplit(url)
    if any(parsed.path.lower().endswith(ext) for ext in (".mp4", ".m4a", ".mp3", ".aac", ".wav", ".opus")) or "stodownload" in parsed.path or "xhscdn.com" in (parsed.hostname or ""):
        cand = job_dir / "direct_stream.media"
        headers = {"User-Agent": user_agent}
        if referer:
            headers["Referer"] = referer
        try:
            with httpx.Client(follow_redirects=True, timeout=120.0, headers=headers) as client:
                with client.stream("GET", url) as resp:
                    if resp.status_code in (200, 206):
                        with cand.open("wb") as fh:
                            for chunk in resp.iter_bytes(65536):
                                fh.write(chunk)
                        if cand.stat().st_size > 2048:
                            probe_media_audio_duration(cand, expected_duration)
                            media_file = cand
        except Exception as exc:
            warnings.append(f"直链音频下载回退 yt-dlp: {exc}")
            try:
                cand.unlink()
            except OSError:
                pass

    if media_file is None:
        extra = ["--user-agent", user_agent]
        if referer:
            extra.extend(["--referer", referer])
        media_file = _download_audio_ytdlp(url, job_dir, extra_args=extra)

    if media_file is None:
        raise ClipperError("media_download_failed", f"无法下载音视频流进行转写: {url[:100]}")

    transcript, tr_warns = transcribe_audio_file(
        media_file,
        work_dir=job_dir,
        model_size=whisper_model,
        backend=whisper_backend,
        duration_hint=expected_duration or 0.0,
    )
    warnings.extend(tr_warns)
    return transcript, str(media_file), warnings


def _format_upload_date(raw: Any) -> str:
    s = str(raw or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s[:10]


def extract_video_or_local_media(
    source: str,
    *,
    platform: str,
    job_id: str,
    job_dir: Path,
    whisper_model: str = "medium",
    whisper_backend: str = "auto",
    subs_only: bool = False,
    title_hint: Optional[str] = None,
    home: Optional[Path] = None,
) -> ExtractorResult:
    warnings: List[str] = []

    # 1. Local audio/video file
    if platform == "local_media":
        local_path = Path(source).expanduser().resolve()
        if not local_path.is_file():
            raise ClipperError("file_not_found", f"本地音视频文件不存在: {source}", platform="local_media")
        dur = probe_media_audio_duration(local_path)
        transcript, tr_warns = transcribe_audio_file(
            local_path,
            work_dir=job_dir,
            model_size=whisper_model,
            backend=whisper_backend,
            duration_hint=dur,
        )
        warnings.extend(tr_warns)
        return ExtractorResult(
            job_id=job_id,
            platform="local_media",
            content_kind="video",
            source_url=str(local_path),
            canonical_url=local_path.as_uri(),
            title=title_hint or local_path.stem,
            transcript=transcript,
            warnings=warnings,
            staging_dir=str(job_dir),
            audio_path=str(local_path),
        )

    # 2. Douyin
    if platform == "douyin":
        resolved = resolve_douyin_short_url(source)
        audio_file: Optional[Path] = None
        meta: Dict[str, Any] = {}
        try:
            audio_file = _download_audio_ytdlp(
                resolved,
                job_dir,
                extra_args=["--retries", "0", "--extractor-retries", "0", "--socket-timeout", "12"],
                timeout=60,
            )
            for info_p in job_dir.glob("*.info.json"):
                meta = json.loads(info_p.read_text(encoding="utf-8"))
                break
        except Exception:
            audio_file = None

        if audio_file is None:
            audio_file, meta = capture_douyin_via_player(resolved, output_dir=job_dir, home=home)

        transcript, tr_warns = transcribe_audio_file(
            audio_file,
            work_dir=job_dir,
            model_size=whisper_model,
            backend=whisper_backend,
            duration_hint=float(meta.get("duration") or 0.0),
        )
        warnings.extend(tr_warns)
        return ExtractorResult(
            job_id=job_id,
            platform="douyin",
            content_kind="video",
            source_url=source,
            canonical_url=resolved,
            title=str(title_hint or meta.get("title") or "抖音视频").strip(),
            author=str(meta.get("uploader") or meta.get("author") or "").strip(),
            published_at=_format_upload_date(meta.get("upload_date")),
            transcript=transcript,
            warnings=warnings,
            staging_dir=str(job_dir),
            audio_path=str(audio_file),
        )

    # 3. YouTube & Bilibili (Subtitles Fast-Path -> Audio Whisper Fallback)
    meta = _ytdlp_metadata(source)
    transcript_opt: Optional[TranscriptPayload] = None
    audio_path_str: Optional[str] = None

    if platform == "youtube":
        transcript_opt = try_subtitles_ytdlp(source, job_dir, language=meta.get("language"), include_auto=True)
        if transcript_opt is None:
            if subs_only:
                raise ClipperError("subtitles_unavailable", "该 YouTube 视频无可用字幕（已开启 --subs-only）。", platform="youtube")
            for client_arg in (
                ["--extractor-args", "youtube:player_client=android;skip=webpage"],
                ["--extractor-args", "youtube:player_client=ios;skip=webpage"],
                ["--extractor-args", "youtube:skip=webpage"],
                [],
            ):
                audio_f = _download_audio_ytdlp(source, job_dir, extra_args=client_arg)
                if audio_f:
                    audio_path_str = str(audio_f)
                    transcript_opt, tr_w = transcribe_audio_file(
                        audio_f,
                        work_dir=job_dir,
                        model_size=whisper_model,
                        backend=whisper_backend,
                        duration_hint=float(meta.get("duration") or 0.0),
                    )
                    warnings.extend(tr_w)
                    break
    elif platform == "bilibili":
        transcript_opt = try_bilibili_subtitles(source, job_dir, meta)
        if transcript_opt is None:
            if subs_only:
                raise ClipperError("subtitles_unavailable", "该 B站视频未获取到可用公开字幕（已开启 --subs-only）。", platform="bilibili")
            audio_f = _download_audio_ytdlp(source, job_dir)
            if audio_f:
                audio_path_str = str(audio_f)
                transcript_opt, tr_w = transcribe_audio_file(
                    audio_f,
                    work_dir=job_dir,
                    model_size=whisper_model,
                    backend=whisper_backend,
                    duration_hint=float(meta.get("duration") or 0.0),
                )
                warnings.extend(tr_w)

    if transcript_opt is None:
        raise ClipperError(
            "video_extract_failed",
            f"无法从 {platform} 获取字幕或音轨: {source}",
            platform=platform,
            next_actions=["确认视频可公开播放，或下载到本地后将文件路径传给 clipper_extract"],
        )

    for info_p in job_dir.glob("*.info.json"):
        try:
            dl_info = json.loads(info_p.read_text(encoding="utf-8"))
            for k in ("title", "uploader", "channel", "upload_date", "webpage_url", "thumbnail", "description"):
                if not meta.get(k) and dl_info.get(k):
                    meta[k] = dl_info[k]
        except Exception:
            pass

    assets = []
    thumb = meta.get("thumbnail")
    if isinstance(thumb, str) and thumb.startswith("http"):
        _, assets, _ = download_assets_and_rewrite_markdown("", page_url=source, job_dir=job_dir, extra_urls=[(thumb, "视频封面", "cover")])

    return ExtractorResult(
        job_id=job_id,
        platform=platform,
        content_kind="video",
        source_url=source,
        canonical_url=str(meta.get("webpage_url") or source),
        title=str(title_hint or meta.get("title") or f"{platform} 视频").strip(),
        author=str(meta.get("uploader") or meta.get("channel") or "").strip(),
        published_at=_format_upload_date(meta.get("upload_date")),
        shownotes_markdown=str(meta.get("description") or "").strip()[:4000],
        assets=assets,
        transcript=transcript_opt,
        warnings=warnings,
        staging_dir=str(job_dir),
        audio_path=audio_path_str,
    )
