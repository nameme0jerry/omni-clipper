"""Xiaohongshu / RedNote extractor (Zero-cookie Mobile UA SSR + Official SRT / Vision OCR + Isolated Profile fallback)."""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from ..browser_profile import fetch_rendered_page, has_saved_profile
from ..models import ClipperError, ExtractorResult, TranscriptPayload, TranscriptSegment
from ..ocr import ocr_assets
from ..staging import download_assets_and_rewrite_markdown


MOBILE_XHS_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)


def extract_balanced_json_object(text: str, marker: str = "__INITIAL_STATE__") -> Optional[Dict[str, Any]]:
    """Locate `window.__INITIAL_STATE__ = {...}` via brace matching and sanitize JS literals (`undefined`/`NaN`)."""
    idx = text.find(marker)
    if idx < 0:
        return None
    eq_idx = text.find("=", idx + len(marker))
    if eq_idx < 0:
        return None
    brace_start = text.find("{", eq_idx)
    if brace_start < 0:
        return None

    depth = 0
    in_str = False
    str_quote = ""
    escaped = False
    end_idx = -1
    for pos in range(brace_start, len(text)):
        ch = text[pos]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == str_quote:
                in_str = False
            continue
        if ch in ('"', "'"):
            in_str = True
            str_quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end_idx = pos + 1
                break
    if end_idx < 0:
        return None

    raw_json = text[brace_start:end_idx]
    # Replace bare JS literals outside strings safely enough for XHS SSR state
    sanitized = re.sub(r":\s*undefined\b", ": null", raw_json)
    sanitized = re.sub(r"\bundefined\b(?=\s*[,\]\}])", "null", sanitized)
    sanitized = re.sub(r":\s*NaN\b", ": null", sanitized)
    try:
        loaded = json.loads(sanitized)
        return loaded if isinstance(loaded, dict) else None
    except ValueError:
        return None


def _find_xhs_note_dict(state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Locate the note payload across both mobile SSR (`noteData.data.noteData`) and desktop SSR (`note.noteDetailMap`)."""
    nd = state.get("noteData")
    if isinstance(nd, dict):
        inner = (nd.get("data") or {}).get("noteData") if isinstance(nd.get("data"), dict) else nd.get("noteData")
        if isinstance(inner, dict) and (inner.get("title") or inner.get("desc") or inner.get("imageList") or inner.get("video")):
            return inner

    note_section = state.get("note")
    if isinstance(note_section, dict):
        detail_map = note_section.get("noteDetailMap")
        if isinstance(detail_map, dict):
            for entry in detail_map.values():
                if isinstance(entry, dict):
                    cand = entry.get("note") if isinstance(entry.get("note"), dict) else entry
                    if isinstance(cand, dict) and (cand.get("title") or cand.get("desc") or cand.get("imageList") or cand.get("video")):
                        return cand
        direct = note_section.get("note")
        if isinstance(direct, dict) and (direct.get("title") or direct.get("desc") or direct.get("imageList")):
            return direct
    return None


def _normalize_xhs_image_url(item: Dict[str, Any]) -> str:
    for key in ("urlDefault", "urlPre", "url", "original"):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            u = val.strip()
            if u.startswith("http://"):
                u = "https://" + u[7:]
            elif u.startswith("//"):
                u = "https:" + u
            return u
    info_list = item.get("infoList")
    if isinstance(info_list, list):
        for info in reversed(info_list):
            if isinstance(info, dict) and isinstance(info.get("url"), str) and info["url"].strip():
                u = info["url"].strip()
                return ("https://" + u[7:]) if u.startswith("http://") else u
    return ""


def parse_srt_blocks(srt_text: str) -> List[TranscriptSegment]:
    """Block-based SRT/VTT parser (never swallows cue indices into text)."""
    clean = (srt_text or "").replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    time_re = re.compile(
        r"(?:(\d{1,2}):)?(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(?:(\d{1,2}):)?(\d{2}):(\d{2})[,.](\d{3})"
    )
    segments: List[TranscriptSegment] = []
    for block in re.split(r"\n\s*\n", clean):
        lines = [ln.strip() for ln in block.strip().splitlines() if ln.strip()]
        if not lines or lines[0].upper().startswith("WEBVTT"):
            continue
        t_idx = -1
        match = None
        for idx, ln in enumerate(lines[:3]):
            m = time_re.search(ln)
            if m:
                t_idx = idx
                match = m
                break
        if match is None:
            continue

        def _sec(h: Optional[str], m_: str, s_: str, ms_: str) -> float:
            return int(h or 0) * 3600 + int(m_) * 60 + int(s_) + int(ms_) / 1000.0

        start = _sec(match.group(1), match.group(2), match.group(3), match.group(4))
        end = _sec(match.group(5), match.group(6), match.group(7), match.group(8))
        txt_lines = [ re.sub(r"<[^>]+>", "", ln).strip() for ln in lines[t_idx + 1 :] ]
        txt = " ".join(x for x in txt_lines if x)
        if txt:
            segments.append(TranscriptSegment(start=start, end=end, text=txt))
    return segments


def _extract_xhs_video_info(note: Dict[str, Any]) -> Tuple[Optional[str], Optional[str], float]:
    """Return `(official_srt_url, direct_video_stream_url, duration_sec)` from Xiaohongshu note dict."""
    video = note.get("video")
    if not isinstance(video, dict):
        return None, None, 0.0

    srt_url: Optional[str] = None
    stream_url: Optional[str] = None
    duration_sec = 0.0

    media_v2_raw = video.get("mediaV2")
    media_v2: Dict[str, Any] = {}
    if isinstance(media_v2_raw, str) and media_v2_raw.strip():
        try:
            media_v2 = json.loads(media_v2_raw)
        except ValueError:
            media_v2 = {}
    elif isinstance(media_v2_raw, dict):
        media_v2 = media_v2_raw

    for container in (media_v2, video, video.get("media") if isinstance(video.get("media"), dict) else {}):
        if not isinstance(container, dict):
            continue
        vid_inner = container.get("video") if isinstance(container.get("video"), dict) else container
        subs = vid_inner.get("subtitles") or container.get("subtitles")
        if isinstance(subs, dict) and not srt_url:
            for k in ("source", "zh-CN", "zh-Hans", "zh", "en"):
                cand = subs.get(k)
                if isinstance(cand, list) and cand and isinstance(cand[0], dict):
                    srt_url = cand[0].get("url") or cand[0].get("subtitle_url")
                elif isinstance(cand, dict):
                    srt_url = cand.get("url") or cand.get("subtitle_url")
                elif isinstance(cand, str) and cand.startswith("http"):
                    srt_url = cand
                if srt_url:
                    break
        stream_obj = vid_inner.get("stream") or container.get("stream")
        if isinstance(stream_obj, dict) and not stream_url:
            for codec in ("h264", "h265", "av1"):
                arr = stream_obj.get(codec)
                if isinstance(arr, list) and arr and isinstance(arr[0], dict):
                    stream_url = arr[0].get("masterUrl") or arr[0].get("master_url")
                    raw_dur = arr[0].get("duration") or vid_inner.get("duration")
                    if isinstance(raw_dur, (int, float)) and raw_dur > 0:
                        # mediaV2 stream duration is often microseconds or milliseconds
                        if raw_dur > 1_000_000:
                            duration_sec = float(raw_dur) / 1_000_000.0
                        elif raw_dur > 10_000:
                            duration_sec = float(raw_dur) / 1_000.0
                        else:
                            duration_sec = float(raw_dur)
                    if stream_url:
                        break
    return srt_url, stream_url, duration_sec


def extract_xiaohongshu(
    url: str,
    *,
    job_id: str,
    job_dir: Path,
    whisper_model: str = "medium",
    whisper_backend: str = "auto",
    subs_only: bool = False,
    home: Optional[Path] = None,
) -> ExtractorResult:
    """
    Extract Xiaohongshu image carousel or video note.
    CRITICAL: Never rewrite xhslink.cn short URLs into bare /explore/<id> URLs!
    """
    raw_input_url = (url or "").strip()
    warnings: List[str] = []
    final_url = raw_input_url
    note: Optional[Dict[str, Any]] = None

    # Tier 1: Zero-cookie Mobile UA SSR direct fetch
    try:
        with httpx.Client(
            follow_redirects=True,
            timeout=20.0,
            headers={"User-Agent": MOBILE_XHS_UA, "Accept-Language": "zh-CN,zh;q=0.9"},
        ) as client:
            resp = client.get(raw_input_url)
            final_url = str(resp.url)
            state = extract_balanced_json_object(resp.text, "__INITIAL_STATE__")
            if state:
                note = _find_xhs_note_dict(state)
    except Exception as exc:
        warnings.append(f"小红书移动 UA 直连异常 ({exc.__class__.__name__})")

    # Tier 2: Isolated Playwright profile fallback when blocked by login/security wall
    if note is None and has_saved_profile("xiaohongshu", home):
        try:
            r_url, r_html, _, live_state = fetch_rendered_page(
                raw_input_url,
                platform="xiaohongshu",
                settle_ms=3500,
                evaluate_js="() => { try { return JSON.parse(JSON.stringify(window.__INITIAL_STATE__ || null)); } catch(e) { return null; } }",
                home=home,
            )
            final_url = r_url
            if isinstance(live_state, dict):
                note = _find_xhs_note_dict(live_state)
            if note is None:
                parsed_state = extract_balanced_json_object(r_html, "__INITIAL_STATE__")
                if parsed_state:
                    note = _find_xhs_note_dict(parsed_state)
        except Exception as exc:
            warnings.append(f"小红书隔离会话读取失败: {exc}")

    if note is None:
        raise ClipperError(
            "auth_required",
            "小红书返回登录墙或安全限制（缺少有效 xsec_token 或需登录授权），未获取到笔记内容。",
            platform="xiaohongshu",
            next_actions=[
                "确认传入的是带分享参数的小红书原始短链（xhslink.cn/...）或含 xsec_token 的完整链接，不要手动删减 URL 参数",
                "在终端运行 `omni-clipper login xiaohongshu` 扫码登录一次隔离会话后重试",
            ],
        )

    note_type = str(note.get("type") or "normal").lower()
    title = str(note.get("title") or "").strip()
    desc = str(note.get("desc") or "").strip()
    if not title:
        title = (desc.splitlines()[0][:40].strip() if desc else "") or "小红书笔记"

    user_info = note.get("user") if isinstance(note.get("user"), dict) else {}
    author = str(user_info.get("nickname") or user_info.get("nickName") or "").strip()

    published = ""
    raw_time = note.get("time") or note.get("lastUpdateTime")
    if isinstance(raw_time, (int, float)) and raw_time > 0:
        ts = raw_time / 1000.0 if raw_time > 10_000_000_000 else float(raw_time)
        published = dt.datetime.fromtimestamp(ts, tz=dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")

    tags: List[str] = []
    for t in note.get("tagList") or []:
        if isinstance(t, dict) and t.get("name"):
            tags.append(str(t["name"]).strip("# "))

    # Mutual exclusion: Video Note vs Image Carousel Note
    if note_type == "video":
        srt_url, stream_url, dur_sec = _extract_xhs_video_info(note)
        transcript: Optional[TranscriptPayload] = None
        if srt_url:
            try:
                with httpx.Client(follow_redirects=True, timeout=15.0, headers={"User-Agent": MOBILE_XHS_UA}) as client:
                    srt_resp = client.get(srt_url)
                    if srt_resp.status_code == 200:
                        segs = parse_srt_blocks(srt_resp.text)
                        if segs:
                            transcript = TranscriptPayload(
                                segments=segs,
                                full_text="\n".join(s.text for s in segs),
                                language="zh",
                                duration_sec=dur_sec or segs[-1].end,
                                source_kind="xhs_srt",
                            )
            except Exception as exc:
                warnings.append(f"小红书官方字幕下载失败，转入语音转写: {exc}")

        if transcript is None:
            if subs_only:
                raise ClipperError("subtitles_unavailable", "该小红书视频无官方字幕（已开启 --subs-only）。", platform="xiaohongshu")
            from .media_video import transcribe_remote_or_stream_video

            # Pass direct stream URL if extracted, else pass untouched original short URL to yt-dlp
            media_target = stream_url or raw_input_url
            transcript, audio_path, tr_warns = transcribe_remote_or_stream_video(
                media_target,
                job_dir=job_dir,
                referer="https://www.xiaohongshu.com/",
                user_agent=MOBILE_XHS_UA,
                whisper_model=whisper_model,
                whisper_backend=whisper_backend,
            )
            warnings.extend(tr_warns)
        else:
            audio_path = None

        return ExtractorResult(
            job_id=job_id,
            platform="xiaohongshu",
            content_kind="video",
            source_url=raw_input_url,
            canonical_url=final_url,
            title=title,
            author=author,
            published_at=published,
            raw_markdown=desc,
            shownotes_markdown=desc,
            transcript=transcript,
            warnings=warnings,
            tags=tags,
            staging_dir=str(job_dir),
            audio_path=audio_path,
        )

    # Image Carousel flow (`normal`): download ordered slides + offline Apple Vision OCR
    img_list = note.get("imageList") or note.get("imagesList") or []
    extra_imgs: List[Tuple[str, str, str]] = []
    for idx, item in enumerate(img_list):
        if isinstance(item, dict):
            u = _normalize_xhs_image_url(item)
            if u:
                extra_imgs.append((u, f"小红书配图 {idx + 1}", "carousel"))

    _, assets, dl_warns = download_assets_and_rewrite_markdown(
        "",
        page_url=final_url,
        job_dir=job_dir,
        extra_urls=extra_imgs,
    )
    warnings.extend(dl_warns)

    ocr_state = ocr_assets(assets, home=home)

    md_blocks: List[str] = []
    if desc:
        md_blocks.append(desc)
    if assets:
        md_blocks.append("### 图集与图中文字")
        for idx, a in enumerate(assets, start=1):
            md_blocks.append(f"![{a.alt or f'配图 {idx}'}]({a.placeholder})")
            if a.ocr_text:
                quoted = "\n".join(f"> {ln}" for ln in a.ocr_text.splitlines() if ln.strip())
                md_blocks.append(f"> **[图 {idx} 识别文字]**\n{quoted}")

    return ExtractorResult(
        job_id=job_id,
        platform="xiaohongshu",
        content_kind="image_note",
        source_url=raw_input_url,
        canonical_url=final_url,
        title=title,
        author=author,
        published_at=published,
        raw_markdown="\n\n".join(md_blocks).strip(),
        assets=assets,
        ocr_status=ocr_state,
        warnings=warnings,
        tags=tags,
        staging_dir=str(job_dir),
    )
