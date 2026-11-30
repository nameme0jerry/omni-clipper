"""WeChat Channels (视频号) extractor via isolated Tencent Yuanbao preview session + local media verification."""

from __future__ import annotations

import datetime as dt
import json
import re
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..browser_profile import _launch_persistent, has_saved_profile, profile_dir
from ..models import ClipperError, ExtractorResult
from ..ocr import ocr_assets
from ..staging import download_assets_and_rewrite_markdown
from .media_video import transcribe_remote_or_stream_video


def normalize_channels_share_url(url: str) -> str:
    """Normalize `weixin.qq.com/sph/<id>` or `channels.weixin.qq.com/finder-preview/pages/sph?id=<id>`."""
    raw = (url or "").strip()
    parsed = urllib.parse.urlsplit(raw)
    host = (parsed.hostname or "").lower()
    if host == "weixin.qq.com":
        m = re.match(r"^/sph/([A-Za-z0-9_-]{3,64})/?$", parsed.path or "")
        if m:
            return f"https://weixin.qq.com/sph/{m.group(1)}"
    if host == "channels.weixin.qq.com" and parsed.path == "/finder-preview/pages/sph":
        qs = urllib.parse.parse_qs(parsed.query)
        cid = (qs.get("id") or [""])[0].strip()
        if re.fullmatch(r"[A-Za-z0-9_-]{3,64}", cid):
            return f"https://weixin.qq.com/sph/{cid}"
    raise ClipperError(
        "invalid_channels_url",
        f"无法识别的微信视频号分享链接格式: {raw}",
        platform="wechat_channels",
        next_actions=[
            "在视频号分享菜单点击“复制链接”获取形如 https://weixin.qq.com/sph/... 的链接",
            "或直接将视频号下载好的本地视频文件路径传给 clipper_extract",
        ],
    )


def _append_url_token(base_url: str, token: str) -> str:
    if not token:
        return base_url
    if token.startswith(("http://", "https://")):
        return token
    if token in base_url:
        return base_url
    clean_tok = token.lstrip("?&")
    sep = "&" if "?" in base_url else "?"
    return f"{base_url}{sep}{clean_tok}"


def _extract_finder_candidates(feed_payload: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any], List[Dict[str, Any]]]:
    data = feed_payload.get("data") if isinstance(feed_payload.get("data"), dict) else feed_payload
    feed_info = data.get("feedInfo") or data.get("feed_info") or {}
    author_info = data.get("authorInfo") or data.get("author_info") or {}
    if not isinstance(feed_info, dict):
        feed_info = {}
    if not isinstance(author_info, dict):
        author_info = {}

    candidates: List[Dict[str, Any]] = []
    default_dur = float(feed_info.get("videoDuration") or feed_info.get("durationSeconds") or 0.0)

    raw_items: List[Tuple[Dict[str, Any], str]] = []
    for key in ("h264VideoInfo", "h265VideoInfo"):
        if isinstance(feed_info.get(key), dict):
            raw_items.append((feed_info[key], ""))
    if feed_info.get("videoUrl"):
        raw_items.append((feed_info, ""))
    if feed_info.get("originVideoUrl"):
        raw_items.append(({"videoUrl": feed_info["originVideoUrl"]}, ""))
    for m in (feed_info.get("mediaList") or [])[:16]:
        if isinstance(m, dict):
            raw_items.append((m, str(m.get("urlToken") or "")))

    seen = set()
    for item, tok in raw_items:
        u_raw = str(item.get("videoUrl") or item.get("mediaUrl") or item.get("url") or "").strip()
        if not u_raw:
            continue
        full_u = _append_url_token(u_raw, tok or str(item.get("urlToken") or ""))
        parsed = urllib.parse.urlsplit(full_u)
        if parsed.scheme != "https" or parsed.hostname != "finder.video.qq.com":
            continue
        if full_u in seen:
            continue
        seen.add(full_u)
        dec_key = str(item.get("decodeKey") or item.get("decryptKey") or "").strip()
        dur = float(item.get("durationSeconds") or item.get("videoPlayLen") or item.get("duration") or default_dur or 0.0)
        candidates.append({"url": full_u, "decode_key": dec_key, "duration_sec": dur})

    return feed_info, author_info, candidates


def extract_wechat_channels(
    url: str,
    *,
    job_id: str,
    job_dir: Path,
    whisper_model: str = "medium",
    whisper_backend: str = "auto",
    home: Optional[Path] = None,
) -> ExtractorResult:
    """
    Resolve WeChat Channels URL via isolated `yuanbao` Playwright session:
    1. POST https://yuanbao.tencent.com/api/weixin/get_parse_result -> playable_url
    2. POST https://channels.weixin.qq.com/finder-preview/api/feed/get_feed_info -> feedInfo & stream
    3. Transcribe real media stream locally via Whisper (never chat LLM summaries).
    """
    sph_url = normalize_channels_share_url(url)

    if not has_saved_profile("yuanbao", home):
        raise ClipperError(
            "auth_required",
            "微信视频号无公开桌面直链，自动解析需要先授权一次隔离的腾讯元宝会话（或改传本地视频文件）。",
            platform="wechat_channels",
            next_actions=[
                "方案 1（自动解析）：在终端执行 `omni-clipper login yuanbao` 扫码登录一次后重试",
                "方案 2（本地兜底）：将视频保存至本地电脑后，直接把本地视频路径传给 clipper_extract",
            ],
        )

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        ctx = _launch_persistent(pw, profile_dir("yuanbao", home), headless=True)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto("https://yuanbao.tencent.com/", wait_until="domcontentloaded", timeout=35000)
            parse_res = page.evaluate(
                """async (targetUrl) => {
                    const r = await fetch('/api/weixin/get_parse_result', {
                        method: 'POST',
                        credentials: 'same-origin',
                        headers: {'content-type': 'application/json', 'accept': 'application/json'},
                        body: JSON.stringify({type: 'video_channel_url', url: targetUrl, scene: 1})
                    });
                    let payload = null;
                    try { payload = await r.json(); } catch (e) {}
                    return {status: r.status, payload};
                }""",
                sph_url,
            )
            status = int((parse_res or {}).get("status") or 0)
            if status in (401, 403):
                raise ClipperError(
                    "auth_required",
                    "腾讯元宝隔离登录态已过期，请重新扫码授权后继续采集视频号。",
                    platform="wechat_channels",
                    next_actions=["omni-clipper login yuanbao"],
                )
            playable_url = str((((parse_res or {}).get("payload") or {}).get("data") or {}).get("playable_url") or "")
            parsed_play = urllib.parse.urlsplit(playable_url)
            qs = urllib.parse.parse_qs(parsed_play.query)
            token = (qs.get("token") or [""])[0]
            eid = (qs.get("eid") or [""])[0]
            if parsed_play.hostname != "channels.weixin.qq.com" or not token or not eid:
                raise ClipperError(
                    "channels_parse_unavailable",
                    "未从视频号预览服务拿到有效播放令牌（分享链接可能已过期或无权访问）。",
                    platform="wechat_channels",
                    next_actions=[
                        "重新从微信复制最新视频号链接，或重新执行 `omni-clipper login yuanbao`",
                        "或将本地视频文件路径直接传给 clipper_extract",
                    ],
                )

            page.goto(playable_url, wait_until="domcontentloaded", timeout=30000)
            feed_res = page.evaluate(
                """async ({token, eid}) => {
                    const r = await fetch('/finder-preview/api/feed/get_feed_info', {
                        method: 'POST',
                        credentials: 'omit',
                        headers: {'content-type': 'application/json', 'accept': 'application/json'},
                        body: JSON.stringify({baseReq: {generalToken: token}, exportId: eid})
                    });
                    let payload = null;
                    try { payload = await r.json(); } catch (e) {}
                    return {status: r.status, payload};
                }""",
                {"token": token, "eid": eid},
            )
        finally:
            try:
                ctx.close()
            except Exception:
                pass

    feed_payload = (feed_res or {}).get("payload")
    if not isinstance(feed_payload, dict):
        raise ClipperError("channels_feed_failed", "视频号预览页未返回有效作品数据。", platform="wechat_channels")

    feed_info, author_info, media_cands = _extract_finder_candidates(feed_payload)
    desc = str(feed_info.get("description") or "").strip()
    raw_title = str(feed_info.get("title") or "").strip()
    title = raw_title or (desc.splitlines()[0][:40].strip() if desc else "") or "微信视频号作品"
    author = str(author_info.get("nickname") or "").strip()

    published = ""
    ct = feed_info.get("createtime")
    if isinstance(ct, (int, float)) and ct > 0:
        published = dt.datetime.fromtimestamp(float(ct), tz=dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")

    pic_info = feed_info.get("picInfo")
    if not media_cands and isinstance(pic_info, list) and pic_info:
        extra_imgs = [
            (str(p.get("url") or p.get("picUrl")), f"视频号配图 {idx + 1}", "carousel")
            for idx, p in enumerate(pic_info)
            if isinstance(p, dict) and str(p.get("url") or p.get("picUrl") or "").startswith("http")
        ]
        _, assets, warns = download_assets_and_rewrite_markdown("", page_url=playable_url, job_dir=job_dir, extra_urls=extra_imgs)
        ocr_state = ocr_assets(assets, home=home)
        blocks = [desc] if desc else []
        for idx, a in enumerate(assets, start=1):
            blocks.append(f"![{a.alt}]({a.placeholder})")
            if a.ocr_text:
                blocks.append("> " + "\n> ".join(a.ocr_text.splitlines()))
        return ExtractorResult(
            job_id=job_id,
            platform="wechat_channels",
            content_kind="image_note",
            source_url=url,
            canonical_url=sph_url,
            title=title,
            author=author,
            published_at=published,
            raw_markdown="\n\n".join(blocks).strip(),
            assets=assets,
            ocr_status=ocr_state,
            warnings=warns,
            staging_dir=str(job_dir),
        )

    unencrypted = [c for c in media_cands if not c.get("decode_key")]
    if not unencrypted:
        raise ClipperError(
            "encrypted_channels_stream",
            "该视频号作品流启用了私有加密（decodeKey），为严守逐字稿真实性红线不使用聊天摘要冒充逐字稿，请改传本地视频文件转写。",
            platform="wechat_channels",
            next_actions=[
                "将视频保存至本机后，直接把本地 MP4/音频文件路径传给 clipper_extract 进行高保真 Whisper 转写",
            ],
        )

    chosen = unencrypted[0]
    transcript, audio_path, warnings = transcribe_remote_or_stream_video(
        chosen["url"],
        job_dir=job_dir,
        referer="https://channels.weixin.qq.com/",
        whisper_model=whisper_model,
        whisper_backend=whisper_backend,
        expected_duration=chosen.get("duration_sec") or None,
    )

    return ExtractorResult(
        job_id=job_id,
        platform="wechat_channels",
        content_kind="video",
        source_url=url,
        canonical_url=sph_url,
        title=title,
        author=author,
        published_at=published,
        raw_markdown=desc,
        shownotes_markdown=desc,
        transcript=transcript,
        warnings=warnings,
        staging_dir=str(job_dir),
        audio_path=audio_path,
    )
