"""Staging workspace, anti-hotlink image downloader, and asset:// placeholder codec."""

from __future__ import annotations

import concurrent.futures
import json
import mimetypes
import os
import re
import shutil
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import httpx

from .config import get_clipper_home
from .models import AssetItem, ClipperError, ExtractorResult


DEFAULT_DESKTOP_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

CONTENT_TYPE_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/avif": ".avif",
    "image/svg+xml": ".svg",
    "image/bmp": ".bmp",
}

# Patterns indicating UI chrome, avatars, QR widgets, or tracking pixels rather than article figures.
UI_NOISE_URL_PATTERNS = (
    r"1x1",
    r"spacer\.gif",
    r"pixel\.gif",
    r"hm\.baidu\.com",
    r"google-analytics\.com",
    r"qrcode",
    r"wx_qrcode",
    r"mmbiz\.qpic\.cn/mmbiz_png/.*(?:qrcode|avatar)",
    r"Base64-Image-Removed",
)
UI_NOISE_ALT_PATTERNS = (
    r"^(?:头像|作者头像|二维码|扫码关注|微信扫一扫|赞赏码|关注公众号|Base64-Image-Removed)$",
)


def default_referer_for_url(image_url: str, page_url: str = "") -> str:
    """Choose the anti-hotlink Referer header expected by major CDNs."""
    host = (urllib.parse.urlsplit(image_url).hostname or "").lower()
    if "qpic.cn" in host or "weixin.qq.com" in host:
        return "https://mp.weixin.qq.com/"
    if "zhimg.com" in host or "zhihu.com" in host:
        return page_url if "zhihu.com" in page_url else "https://www.zhihu.com/"
    if "sinaimg.cn" in host or "weibo.com" in host:
        return "https://weibo.com/"
    if "xhscdn.com" in host or "xiaohongshu.com" in host or "rednote.com" in host:
        return "https://www.xiaohongshu.com/"
    if "hdslb.com" in host or "bilibili.com" in host:
        return "https://www.bilibili.com/"
    if page_url:
        parts = urllib.parse.urlsplit(page_url)
        if parts.scheme and parts.netloc:
            return f"{parts.scheme}://{parts.netloc}/"
    return ""


def is_ui_noise_image(url: str, alt: str = "") -> bool:
    raw = (url or "").strip()
    if not raw or raw.startswith("data:") or raw.startswith("blob:"):
        return True
    for pat in UI_NOISE_URL_PATTERNS:
        if re.search(pat, raw, re.IGNORECASE):
            return True
    clean_alt = (alt or "").strip()
    if clean_alt:
        for pat in UI_NOISE_ALT_PATTERNS:
            if re.search(pat, clean_alt, re.IGNORECASE):
                return True
    return False


def guess_image_extension(url: str, content_type: str = "") -> str:
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct in CONTENT_TYPE_EXT:
        return CONTENT_TYPE_EXT[ct]
    parsed = urllib.parse.urlsplit(url)
    # WeChat URLs specify format via ?wx_fmt=png|jpeg|gif|webp
    qs = urllib.parse.parse_qs(parsed.query)
    wx_fmt = (qs.get("wx_fmt") or [""])[0].lower()
    if wx_fmt in ("png", "gif", "webp", "avif"):
        return f".{wx_fmt}"
    if wx_fmt in ("jpeg", "jpg"):
        return ".jpg"
    ext = os.path.splitext(parsed.path)[1].lower()
    if ext in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".svg", ".bmp"):
        return ".jpg" if ext == ".jpeg" else ext
    guessed = mimetypes.guess_extension(ct) if ct else None
    return guessed if guessed in (".jpg", ".png", ".gif", ".webp") else ".jpg"


def create_staging_job(home: Optional[Path] = None) -> Tuple[str, Path]:
    base = (home or get_clipper_home()) / "staging"
    base.mkdir(parents=True, exist_ok=True)
    prune_expired_staging(base, max_age_hours=24.0)
    job_id = f"job_{int(time.time())}_{uuid.uuid4().hex[:8]}"
    job_dir = base / job_id
    (job_dir / "assets").mkdir(parents=True, exist_ok=True)
    return job_id, job_dir


def prune_expired_staging(staging_root: Path, max_age_hours: float = 24.0) -> None:
    if not staging_root.is_dir():
        return
    cutoff = time.time() - max_age_hours * 3600.0
    for child in staging_root.iterdir():
        try:
            if child.is_dir() and child.stat().st_mtime < cutoff:
                shutil.rmtree(child, ignore_errors=True)
        except OSError:
            continue


def cleanup_job_media(job_dir: Path) -> None:
    """Remove large temporary audio/video intermediates after successful save while keeping small manifest."""
    if not job_dir.is_dir():
        return
    for item in job_dir.rglob("*"):
        if item.is_file() and item.suffix.lower() in (".mp3", ".m4a", ".wav", ".aac", ".mp4", ".webm", ".part", ".media", ".opus"):
            try:
                item.unlink()
            except OSError:
                pass


def save_job_manifest(result: ExtractorResult) -> Path:
    job_dir = Path(result.staging_dir)
    job_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = job_dir / "manifest.json"
    manifest_path.write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest_path


def load_job_manifest(job_id: str, home: Optional[Path] = None) -> ExtractorResult:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{4,80}", job_id or ""):
        raise ClipperError("invalid_job_id", f"非法 job_id: {job_id!r}")
    manifest_path = (home or get_clipper_home()) / "staging" / job_id / "manifest.json"
    if not manifest_path.is_file():
        raise ClipperError(
            "job_not_found",
            f"未找到暂存任务 {job_id}（可能已过期清理），请先重新调用 clipper_extract。",
        )
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    return ExtractorResult.from_dict(data)


def download_assets_and_rewrite_markdown(
    markdown: str,
    *,
    page_url: str,
    job_dir: Path,
    extra_urls: Optional[Iterable[Tuple[str, str, str]]] = None,
    cookies: Optional[Dict[str, str]] = None,
    max_images: int = 60,
) -> Tuple[str, List[AssetItem], List[str]]:
    """
    Find Markdown images `![alt](http...)` + optional `extra_urls` `(url, alt, kind)`,
    concurrently download anti-hotlink images into `job_dir/assets/`, and replace
    content image URLs with compact `asset://img_XX.ext` placeholders.
    """
    assets_dir = job_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    warnings: List[str] = []

    # Protect inline paragraph-tail images on WeChat/blogs by splitting adjacent text + image cleanly
    # while never deleting surrounding text.
    md_img_re = re.compile(r"!\[([^\]]*)\]\((https?://[^\s)]+)\)")

    ordered_candidates: List[Tuple[str, str, str]] = []
    seen_urls: Dict[str, int] = {}

    for match in md_img_re.finditer(markdown or ""):
        alt, url = match.group(1).strip(), match.group(2).strip()
        if is_ui_noise_image(url, alt):
            continue
        if url not in seen_urls and len(ordered_candidates) < max_images:
            seen_urls[url] = len(ordered_candidates)
            ordered_candidates.append((url, alt, "image"))

    for url, alt, kind in extra_urls or []:
        u = (url or "").strip()
        if not u or is_ui_noise_image(u, alt):
            continue
        if u not in seen_urls and len(ordered_candidates) < max_images:
            seen_urls[u] = len(ordered_candidates)
            ordered_candidates.append((u, alt, kind))

    if not ordered_candidates:
        # Strip obvious UI noise images from markdown without touching surrounding paragraph text
        cleaned = md_img_re.sub(
            lambda m: "" if is_ui_noise_image(m.group(2), m.group(1)) else m.group(0),
            markdown or "",
        )
        return cleaned, [], warnings

    def _fetch_one(idx_and_item: Tuple[int, Tuple[str, str, str]]) -> Tuple[int, Optional[AssetItem], Optional[str]]:
        idx, (url, alt, kind) = idx_and_item
        headers = {"User-Agent": DEFAULT_DESKTOP_UA, "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"}
        ref = default_referer_for_url(url, page_url)
        if ref:
            headers["Referer"] = ref
        try:
            with httpx.Client(follow_redirects=True, timeout=20.0, headers=headers, cookies=cookies) as client:
                resp = client.get(url)
                if resp.status_code != 200 or not resp.content:
                    return idx, None, f"图片下载失败 (HTTP {resp.status_code}): {url[:80]}"
                ct = resp.headers.get("content-type", "")
                if ct and not ct.lower().startswith(("image/", "application/octet-stream")):
                    return idx, None, f"非图片响应 ({ct}): {url[:80]}"
                if len(resp.content) < 120:
                    # Tiny tracking pixel
                    return idx, None, None
                ext = guess_image_extension(url, ct)
                asset_id = f"img_{idx + 1:02d}{ext}"
                dest = assets_dir / asset_id
                dest.write_bytes(resp.content)
                return (
                    idx,
                    AssetItem(
                        asset_id=asset_id,
                        placeholder=f"asset://{asset_id}",
                        local_path=str(dest),
                        original_url=url,
                        kind=kind,
                        alt=alt,
                        bytes_size=len(resp.content),
                    ),
                    None,
                )
        except Exception as exc:
            return idx, None, f"图片下载异常 ({exc.__class__.__name__}): {url[:80]}"

    url_to_asset: Dict[str, AssetItem] = {}
    ordered_assets: List[AssetItem] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(ordered_candidates))) as pool:
        results = sorted(pool.map(_fetch_one, enumerate(ordered_candidates)), key=lambda r: r[0])

    for _, asset, warn in results:
        if warn:
            warnings.append(warn)
        if asset is not None:
            url_to_asset[asset.original_url] = asset
            ordered_assets.append(asset)

    def _replace_md(match: re.Match[str]) -> str:
        alt, url = match.group(1).strip(), match.group(2).strip()
        if is_ui_noise_image(url, alt):
            return ""
        asset = url_to_asset.get(url)
        if asset:
            return f"\n\n![{alt}]({asset.placeholder})\n\n"
        return match.group(0)

    rewritten = md_img_re.sub(_replace_md, markdown or "")
    rewritten = re.sub(r"\n{3,}", "\n\n", rewritten).strip()
    return rewritten, ordered_assets, warnings


def sanitize_filename(title: str, max_len: int = 60) -> str:
    """Cross-platform safe filename (Windows/macOS/Linux)."""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (title or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._")
    if not cleaned:
        cleaned = "未命名笔记"
    return cleaned[:max_len].rstrip(" ._") or "未命名笔记"
