"""Bounded Douyin player audio stream capture with duration verification and optional isolated profile."""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from ..browser_profile import _launch_persistent, find_system_chrome, has_saved_profile, profile_dir
from ..models import ClipperError
from ..staging import DEFAULT_DESKTOP_UA


DOUYIN_MEDIA_HOSTS = ("douyinvod.com", "douyinvod.cn", "bytevcloudcdn.com", "ixigua.com", "zjcdn.com", "amemv.com")


def extract_douyin_work_id(url: str) -> Tuple[str, Optional[str]]:
    """Return `(kind, aweme_id)` where kind is `video` or `note`."""
    m = re.search(r"/(?:share/)?(video|note)/(\d+)", url)
    if m:
        return m.group(1), m.group(2)
    parsed = urllib.parse.urlsplit(url)
    qs = urllib.parse.parse_qs(parsed.query)
    modal = (qs.get("modal_id") or qs.get("aweme_id") or [None])[0]
    if modal and str(modal).isdigit():
        return "video", str(modal)
    return "video", None


def resolve_douyin_short_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url.strip())
    if (parsed.hostname or "").lower() != "v.douyin.com":
        return url.strip()
    try:
        with httpx.Client(
            follow_redirects=True,
            timeout=15.0,
            headers={"User-Agent": DEFAULT_DESKTOP_UA},
        ) as client:
            resp = client.get(url.strip())
            return str(resp.url)
    except Exception:
        return url.strip()


def probe_media_audio_duration(media_path: Path, expected_sec: Optional[float] = None) -> float:
    """Verify `media_path` actually contains an audio stream and matches expected duration within tolerance."""
    ffprobe = shutil.which("ffprobe") or "/opt/homebrew/bin/ffprobe"
    duration = 0.0
    has_audio = False

    if Path(ffprobe).is_file():
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_streams",
                "-show_format",
                str(media_path),
            ],
            capture_output=True,
            text=True,
            timeout=25,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            info = json.loads(proc.stdout)
            streams = info.get("streams") or []
            has_audio = any(s.get("codec_type") == "audio" for s in streams if isinstance(s, dict))
            fmt_dur = (info.get("format") or {}).get("duration")
            if fmt_dur:
                duration = float(fmt_dur)
            elif streams:
                durs = [float(s["duration"]) for s in streams if isinstance(s, dict) and s.get("duration")]
                if durs:
                    duration = max(durs)
    else:
        # PyAV fallback bundled with faster-whisper
        try:
            import av  # type: ignore

            with av.open(str(media_path)) as container:
                has_audio = bool(container.streams.audio)
                if container.duration:
                    duration = float(container.duration) / 1_000_000.0
        except Exception:
            has_audio = media_path.stat().st_size > 8192

    if not has_audio:
        raise ClipperError("audio_stream_missing", "捕获到的媒体流不包含音轨（纯画面分片），已拒绝作为转写输入。", platform="douyin")

    if expected_sec and expected_sec > 3.0 and duration > 0:
        tol = max(1.5, expected_sec * 0.015)
        if math.fabs(duration - expected_sec) > tol:
            raise ClipperError(
                "incomplete_media_segment",
                f"媒体流时长 ({duration:.1f}s) 与原片时长 ({expected_sec:.1f}s) 不符，拒绝残缺分片。",
                platform="douyin",
            )
    return duration


def capture_douyin_via_player(
    url: str,
    *,
    output_dir: Path,
    home: Optional[Path] = None,
) -> Tuple[Path, Dict[str, Any]]:
    """
    Open Douyin video page in Playwright, capture audio-first media URLs from player network responses,
    download with Referer, and verify audio stream completeness.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise ClipperError(
            "playwright_missing",
            "抖音网页播放器回退需要安装 playwright。",
            platform="douyin",
            next_actions=["pip install playwright && playwright install chromium"],
        ) from exc

    resolved_url = resolve_douyin_short_url(url)
    kind, aweme_id = extract_douyin_work_id(resolved_url)
    target_url = f"https://www.douyin.com/{kind}/{aweme_id}" if aweme_id else resolved_url

    captured_candidates: List[Tuple[int, str]] = []

    def _rank_media(u: str, content_type: str) -> Optional[int]:
        host = (urllib.parse.urlsplit(u).hostname or "").lower()
        if not any(host == d or host.endswith("." + d) for d in DOUYIN_MEDIA_HOSTS):
            return None
        ct = (content_type or "").lower()
        if ct.startswith("audio/") or "media-audio" in u.lower():
            return 0  # Pure audio stream preferred
        if ct.startswith("video/") or ".mp4" in u.lower():
            return 1
        return None

    use_profile = has_saved_profile("douyin", home)
    with sync_playwright() as pw:
        browser = None
        if use_profile:
            ctx = _launch_persistent(pw, profile_dir("douyin", home), headless=False)
        else:
            chrome_bin = find_system_chrome()
            launch_kwargs: Dict[str, Any] = {
                "headless": False,
                "args": ["--mute-audio", "--disable-blink-features=AutomationControlled"],
            }
            if chrome_bin:
                launch_kwargs["executable_path"] = chrome_bin
            browser = pw.chromium.launch(**launch_kwargs)
            ctx = browser.new_context(user_agent=DEFAULT_DESKTOP_UA, viewport={"width": 1280, "height": 860})

        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()

            def on_response(resp: Any) -> None:
                try:
                    if resp.status not in (200, 206):
                        return
                    ct = resp.headers.get("content-type", "")
                    rk = _rank_media(resp.url, ct)
                    if rk is not None:
                        captured_candidates.append((rk, resp.url))
                except Exception:
                    pass

            page.on("response", on_response)
            page.goto(target_url, wait_until="domcontentloaded", timeout=35000)

            deadline = time.monotonic() + 18.0
            meta: Dict[str, Any] = {"title": "", "duration": 0.0, "author": ""}
            while time.monotonic() < deadline:
                state = page.evaluate(
                    """() => {
                        const txt = document.body ? document.body.innerText : '';
                        const captcha = /验证码|滑块验证|请完成验证|访问验证/.test(document.title + ' ' + txt.slice(0, 600));
                        const v = document.querySelector('video');
                        if (v) { v.muted = true; v.play().catch(() => {}); }
                        const dur = v && Number.isFinite(v.duration) && v.duration > 0 ? v.duration : 0;
                        const h1 = document.querySelector('h1, [data-e2e="detail-video-info"]');
                        return {
                            captcha,
                            duration: dur,
                            title: (h1 ? h1.textContent : document.title || '').trim(),
                            src: v ? (v.currentSrc || v.src || '') : ''
                        };
                    }"""
                )
                if state.get("captcha") and not captured_candidates:
                    raise ClipperError(
                        "verification_required",
                        "抖音触发滑块或访问验证，未暴露音视频流。",
                        platform="douyin",
                        next_actions=[
                            "在终端运行 `omni-clipper login douyin` 完成一次人工滑块/扫码验证后重试",
                            "或将视频下载到本地后把文件路径传给 clipper_extract 走本地转写",
                        ],
                    )
                if state.get("duration"):
                    meta["duration"] = float(state["duration"])
                if state.get("title"):
                    t_clean = re.sub(r"\s*-\s*抖音$", "", str(state["title"])).strip()
                    if t_clean:
                        meta["title"] = t_clean
                src = str(state.get("src") or "")
                if src.startswith("https://"):
                    captured_candidates.append((1, src))
                if meta["duration"] > 0 and captured_candidates:
                    break
                page.wait_for_timeout(500)

            cookie_jar = {c["name"]: c["value"] for c in ctx.cookies() if c.get("name")}
        finally:
            try:
                ctx.close()
            except Exception:
                pass
            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    pass

    if not captured_candidates:
        raise ClipperError(
            "player_media_missing",
            "抖音播放器未暴露可下载的音视频流（可能需要登录或作品为图文/不可见状态）。",
            platform="douyin",
            next_actions=[
                "运行 `omni-clipper login douyin` 授权隔离会话后重试",
                "若已有本地视频文件，直接传入文件路径转写",
            ],
        )

    seen = set()
    ranked_urls: List[str] = []
    for _, u in sorted(captured_candidates, key=lambda item: item[0]):
        if u not in seen:
            seen.add(u)
            ranked_urls.append(u)

    last_err: Optional[Exception] = None
    for idx, media_url in enumerate(ranked_urls[:4]):
        part = output_dir / f"douyin_track_{idx}.part"
        try:
            with httpx.Client(
                follow_redirects=True,
                timeout=90.0,
                headers={"User-Agent": DEFAULT_DESKTOP_UA, "Referer": "https://www.douyin.com/"},
                cookies=cookie_jar,
            ) as client:
                with client.stream("GET", media_url) as resp:
                    if resp.status_code not in (200, 206):
                        continue
                    with part.open("wb") as fh:
                        for chunk in resp.iter_bytes(65536):
                            fh.write(chunk)
            dur = probe_media_audio_duration(part, meta.get("duration") or None)
            final_media = output_dir / f"douyin_audio_{idx}.mp4"
            part.replace(final_media)
            meta["duration"] = dur
            return final_media, meta
        except Exception as exc:
            last_err = exc
            try:
                part.unlink()
            except OSError:
                pass

    if isinstance(last_err, ClipperError):
        raise last_err
    raise ClipperError("douyin_download_failed", f"抖音音轨下载校验未通过: {last_err}", platform="douyin")
