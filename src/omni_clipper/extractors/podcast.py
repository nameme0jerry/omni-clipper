"""Podcast extractor for Xiaoyuzhou, Apple Podcasts, RSS feeds, and direct audio episodes."""

from __future__ import annotations

import datetime as dt
import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from bs4 import BeautifulSoup

from ..models import ClipperError, ExtractorResult
from ..staging import DEFAULT_DESKTOP_UA, download_assets_and_rewrite_markdown
from .html_to_md import html_fragment_to_markdown
from .media_video import transcribe_remote_or_stream_video


def _extract_xiaoyuzhou_episode(url: str) -> Tuple[str, str, str, str, str, float, Optional[str]]:
    """Return `(title, podcast_name, published, shownotes_md, audio_url, duration_sec, cover_url)`."""
    with httpx.Client(follow_redirects=True, timeout=20.0, headers={"User-Agent": DEFAULT_DESKTOP_UA}) as client:
        resp = client.get(url)
        resp.raise_for_status()
        raw_html = resp.text

    soup = BeautifulSoup(raw_html, "lxml")
    next_script = soup.find("script", attrs={"id": "__NEXT_DATA__"})
    if next_script and next_script.string:
        data = json.loads(next_script.string)
        ep = ((data.get("props") or {}).get("pageProps") or {}).get("episode") or {}
        if isinstance(ep, dict):
            title = str(ep.get("title") or "").strip()
            pod_name = str(((ep.get("podcast") or {}).get("title")) or "").strip()
            enclosure = ep.get("enclosure") if isinstance(ep.get("enclosure"), dict) else {}
            media_src = ((ep.get("media") or {}).get("source") or {}) if isinstance(ep.get("media"), dict) else {}
            audio_url = str(enclosure.get("url") or media_src.get("url") or ep.get("mediaKey") or "").strip()
            shownotes_html = str(ep.get("shownotes") or ep.get("description") or "")
            shownotes_md = html_fragment_to_markdown(shownotes_html, base_url=url)
            dur = float(ep.get("duration") or 0.0)
            pub_raw = str(ep.get("pubDate") or "")[:10]
            img_obj = ep.get("image") if isinstance(ep.get("image"), dict) else {}
            cover = img_obj.get("largePicUrl") or img_obj.get("middlePicUrl") or ((ep.get("podcast") or {}).get("image") or {}).get("largePicUrl")
            if audio_url.startswith("http"):
                return title, pod_name, pub_raw, shownotes_md, audio_url, dur, cover

    # og:audio fallback on Xiaoyuzhou SSR
    og_audio = soup.find("meta", attrs={"property": "og:audio"})
    og_title = soup.find("meta", attrs={"property": "og:title"})
    if og_audio and (og_audio.get("content") or "").startswith("http"):
        return (
            (og_title.get("content") if og_title else "小宇宙播客单集") or "小宇宙播客单集",
            "",
            "",
            "",
            str(og_audio.get("content")).strip(),
            0.0,
            None,
        )
    raise ClipperError("podcast_audio_missing", f"未能从小宇宙页面解析出公开音频流: {url}", platform="podcast")


def _extract_apple_podcasts_episode(url: str) -> Tuple[str, str, str, str, str, float, Optional[str]]:
    parsed = urllib.parse.urlsplit(url)
    qs = urllib.parse.parse_qs(parsed.query)
    ep_id = (qs.get("i") or [""])[0].strip()
    if not ep_id or not ep_id.isdigit():
        raise ClipperError(
            "apple_podcast_episode_id_missing",
            "Apple Podcasts 剪藏需要具体单集链接（URL 需包含 `?i=<单集ID>` 参数）。",
            platform="podcast",
        )
    lookup_url = f"https://itunes.apple.com/lookup?entity=podcastEpisode&id={ep_id}"
    with httpx.Client(follow_redirects=True, timeout=20.0, headers={"User-Agent": DEFAULT_DESKTOP_UA}) as client:
        resp = client.get(lookup_url)
        resp.raise_for_status()
        payload = resp.json()

    results = payload.get("results") or []
    ep = next((r for r in results if isinstance(r, dict) and str(r.get("trackId")) == ep_id), None)
    if not isinstance(ep, dict):
        raise ClipperError("podcast_episode_not_found", f"iTunes Lookup 未找到指定播客单集 ID={ep_id}", platform="podcast")

    audio_url = str(ep.get("episodeUrl") or ep.get("enclosureUrl") or ep.get("previewUrl") or "").strip()
    if not audio_url.startswith("http"):
        raise ClipperError("podcast_audio_missing", "该 Apple Podcasts 单集未提供公开音频流。", platform="podcast")

    title = str(ep.get("trackName") or "Apple Podcasts 单集").strip()
    author = str(ep.get("collectionName") or ep.get("artistName") or "").strip()
    pub = str(ep.get("releaseDate") or "")[:10]
    desc = str(ep.get("description") or ep.get("shortDescription") or "").strip()
    dur_ms = ep.get("trackTimeMillis")
    dur = float(dur_ms) / 1000.0 if isinstance(dur_ms, (int, float)) and dur_ms > 0 else 0.0
    cover = ep.get("artworkUrl600") or ep.get("artworkUrl160")
    return title, author, pub, desc, audio_url, dur, str(cover) if cover else None


def _extract_rss_or_direct_audio(url: str) -> Tuple[str, str, str, str, str, float, Optional[str]]:
    parsed = urllib.parse.urlsplit(url)
    if parsed.path.lower().endswith((".mp3", ".m4a", ".wav", ".aac", ".ogg", ".opus")):
        stem = Path(parsed.path).stem or "播客音频"
        return stem, "", dt.date.today().isoformat(), "", url, 0.0, None

    with httpx.Client(follow_redirects=True, timeout=25.0, headers={"User-Agent": DEFAULT_DESKTOP_UA}) as client:
        resp = client.get(url)
        resp.raise_for_status()
        ct = (resp.headers.get("content-type") or "").lower()
        if ct.startswith("audio/"):
            return Path(parsed.path).stem or "播客音频", "", "", "", str(resp.url), 0.0, None
        text = resp.text

    # Parse RSS XML latest item or webpage <audio>/<enclosure>
    if "<rss" in text[:1000].lower() or "<feed" in text[:1000].lower():
        root = ET.fromstring(text)
        channel = root.find("channel")
        pod_title = (channel.findtext("title") or "").strip() if channel is not None else ""
        item = channel.find("item") if channel is not None else root.find(".//item")
        if item is not None:
            ep_title = (item.findtext("title") or "RSS 播客单集").strip()
            enc = item.find("enclosure")
            audio_u = (enc.get("url") if enc is not None else "") or ""
            desc_raw = item.findtext("description") or ""
            pub = (item.findtext("pubDate") or "")[:16]
            if audio_u.startswith("http"):
                return ep_title, pod_title, pub, html_fragment_to_markdown(desc_raw, base_url=url), audio_u, 0.0, None

    soup = BeautifulSoup(text, "lxml")
    audio_el = soup.select_one("audio[src], audio source[src]")
    og_audio = soup.find("meta", attrs={"property": "og:audio"})
    audio_u = (
        (audio_el.get("src") if audio_el else None)
        or (og_audio.get("content") if og_audio else None)
        or ""
    )
    if str(audio_u).startswith("http"):
        t_el = soup.find("h1") or soup.title
        t_str = t_el.get_text(" ", strip=True) if t_el else "播客单集"
        return t_str, "", "", "", str(audio_u), 0.0, None

    raise ClipperError("podcast_audio_missing", f"未能从播客链接解析出音频地址: {url}", platform="podcast")


def extract_podcast(
    url: str,
    *,
    job_id: str,
    job_dir: Path,
    whisper_model: str = "medium",
    whisper_backend: str = "auto",
    home: Optional[Path] = None,
) -> ExtractorResult:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if "xiaoyuzhoufm.com" in host:
        title, author, pub, shownotes, audio_url, dur, cover = _extract_xiaoyuzhou_episode(url)
    elif "podcasts.apple.com" in host:
        title, author, pub, shownotes, audio_url, dur, cover = _extract_apple_podcasts_episode(url)
    else:
        title, author, pub, shownotes, audio_url, dur, cover = _extract_rss_or_direct_audio(url)

    transcript, audio_path, warnings = transcribe_remote_or_stream_video(
        audio_url,
        job_dir=job_dir,
        referer=url,
        whisper_model=whisper_model,
        whisper_backend=whisper_backend,
        expected_duration=dur if dur > 0 else None,
    )

    assets = []
    if cover and cover.startswith("http"):
        _, assets, dl_warns = download_assets_and_rewrite_markdown(
            "",
            page_url=url,
            job_dir=job_dir,
            extra_urls=[(cover, "播客封面", "cover")],
        )
        warnings.extend(dl_warns)

    return ExtractorResult(
        job_id=job_id,
        platform="podcast",
        content_kind="podcast",
        source_url=url,
        canonical_url=url,
        title=title,
        author=author,
        published_at=pub,
        raw_markdown=shownotes,
        shownotes_markdown=shownotes,
        assets=assets,
        transcript=transcript,
        warnings=warnings,
        staging_dir=str(job_dir),
        audio_path=audio_path,
    )
