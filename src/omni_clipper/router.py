"""Unified source router mapping URLs and local media files to their specialized extractors."""

from __future__ import annotations

import os
import urllib.parse
from pathlib import Path
from typing import Optional

from .config import get_clipper_home, load_config
from .models import ClipperError, ExtractorResult
from .staging import create_staging_job, save_job_manifest


MEDIA_EXTENSIONS = {".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg", ".opus", ".mp4", ".mkv", ".mov", ".webm", ".m4v"}


def _host_matches(host: str, domains: tuple[str, ...]) -> bool:
    h = (host or "").lower().rstrip(".")
    return any(h == d or h.endswith("." + d) for d in domains)


def detect_source_platform(source: str) -> str:
    """Classify a URL or local file path into one of the supported platform keys."""
    raw = (source or "").strip()
    if not raw:
        raise ClipperError("empty_source", "未提供待剪藏的 URL 或本地文件路径。")

    # Local media file path
    expanded = Path(raw).expanduser()
    if not raw.startswith(("http://", "https://")) and (expanded.is_file() or expanded.suffix.lower() in MEDIA_EXTENSIONS):
        return "local_media"

    # Handle pasted WeChat URLs wrapped in smart quotes or missing https://
    probe = raw.strip("\"'“”‘’「」『』<>")
    if probe.startswith("mp.weixin.qq.com/"):
        probe = "https://" + probe

    try:
        parsed = urllib.parse.urlsplit(probe)
    except ValueError as exc:
        raise ClipperError("invalid_url", f"无法解析输入链接: {raw!r}") from exc

    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ClipperError("invalid_url", f"仅支持 HTTP(S) 链接或本地音视频文件路径: {raw!r}")

    host = parsed.hostname.lower().rstrip(".")
    path = parsed.path or ""

    if host == "mp.weixin.qq.com":
        return "wechat_mp"
    if (host == "weixin.qq.com" and path.startswith("/sph")) or _host_matches(host, ("channels.weixin.qq.com",)):
        return "wechat_channels"
    if _host_matches(host, ("xiaohongshu.com", "xhslink.com", "xhslink.cn", "rednote.com")):
        return "xiaohongshu"
    if _host_matches(host, ("zhihu.com",)):
        return "zhihu"
    if _host_matches(host, ("weibo.com", "weibo.cn")):
        return "weibo"
    if _host_matches(host, ("bilibili.com", "b23.tv")):
        if path.startswith(("/opus/", "/read/cv")):
            return "bilibili_article"
        return "bilibili"
    if _host_matches(host, ("youtube.com", "youtu.be")):
        return "youtube"
    if _host_matches(host, ("douyin.com", "iesdouyin.com")):
        return "douyin"
    if _host_matches(
        host,
        (
            "xiaoyuzhoufm.com",
            "podcasts.apple.com",
            "castro.fm",
            "overcast.fm",
            "pocketcasts.com",
            "lizhi.fm",
            "ximalaya.com",
        ),
    ) or path.lower().endswith((".rss", ".xml", ".mp3", ".m4a")):
        return "podcast"
    return "web"


def extract_source(
    source: str,
    *,
    whisper_model: Optional[str] = None,
    whisper_backend: Optional[str] = None,
    subs_only: bool = False,
    title_hint: Optional[str] = None,
    home: Optional[Path] = None,
) -> ExtractorResult:
    """Route `source` to its deterministic extractor, persist staging manifest, and return `ExtractorResult`."""
    base_home = home or get_clipper_home()
    cfg = load_config(base_home)
    model = whisper_model or cfg.default_whisper_model or "medium"
    backend = whisper_backend or cfg.default_whisper_backend or "auto"

    platform = detect_source_platform(source)
    job_id, job_dir = create_staging_job(base_home)

    if platform == "wechat_mp":
        from .extractors.wechat_mp import extract_wechat_article

        res = extract_wechat_article(source, job_id=job_id, job_dir=job_dir, home=base_home)
    elif platform == "xiaohongshu":
        from .extractors.xiaohongshu import extract_xiaohongshu

        res = extract_xiaohongshu(
            source,
            job_id=job_id,
            job_dir=job_dir,
            whisper_model=model,
            whisper_backend=backend,
            subs_only=subs_only,
            home=base_home,
        )
    elif platform == "zhihu":
        from .extractors.zhihu import extract_zhihu

        res = extract_zhihu(source, job_id=job_id, job_dir=job_dir, home=base_home)
    elif platform == "weibo":
        from .extractors.weibo import extract_weibo

        res = extract_weibo(source, job_id=job_id, job_dir=job_dir, home=base_home)
    elif platform == "bilibili_article":
        from .extractors.web_generic import extract_web_page

        res = extract_web_page(source, job_id=job_id, job_dir=job_dir, platform_label="bilibili", home=base_home)
    elif platform in ("youtube", "bilibili", "douyin", "local_media"):
        from .extractors.media_video import extract_video_or_local_media

        res = extract_video_or_local_media(
            source,
            platform=platform,
            job_id=job_id,
            job_dir=job_dir,
            whisper_model=model,
            whisper_backend=backend,
            subs_only=subs_only,
            title_hint=title_hint,
            home=base_home,
        )
    elif platform == "podcast":
        from .extractors.podcast import extract_podcast

        res = extract_podcast(
            source,
            job_id=job_id,
            job_dir=job_dir,
            whisper_model=model,
            whisper_backend=backend,
            home=base_home,
        )
    elif platform == "wechat_channels":
        from .extractors.wechat_channels import extract_wechat_channels

        res = extract_wechat_channels(
            source,
            job_id=job_id,
            job_dir=job_dir,
            whisper_model=model,
            whisper_backend=backend,
            home=base_home,
        )
    else:
        from .extractors.web_generic import extract_web_page

        res = extract_web_page(source, job_id=job_id, job_dir=job_dir, platform_label="web", home=base_home)

    if title_hint and title_hint.strip():
        res.title = title_hint.strip()
    save_job_manifest(res)
    return res
