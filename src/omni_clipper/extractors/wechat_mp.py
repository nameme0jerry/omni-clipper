"""WeChat Official Account (mp.weixin.qq.com) article extractor."""

from __future__ import annotations

import datetime as dt
import html
import re
from pathlib import Path
from typing import List, Optional, Tuple

import httpx
from bs4 import BeautifulSoup

from ..browser_profile import fetch_rendered_page
from ..models import ClipperError, ExtractorResult
from ..staging import DEFAULT_DESKTOP_UA, download_assets_and_rewrite_markdown
from .html_to_md import html_fragment_to_markdown


WECHAT_PLACEHOLDER_TITLES = {
    "weixin official accounts platform",
    "微信公众平台",
    "环境异常",
    "验证",
    "403 forbidden",
    "参数错误",
}


def normalize_wechat_url(raw: str) -> str:
    s = (raw or "").strip()
    s = s.strip("\"'“”‘’「」『』<>")
    s = re.sub(r"\\+([:/&?=#%])", r"\1", s)
    s = html.unescape(s)
    if s.startswith("mp.weixin.qq.com/"):
        s = "https://" + s
    return s


def _parse_wechat_html(raw_html: str, final_url: str) -> Tuple[str, str, str, str, bool]:
    """Return `(title, author, published_at, body_md, is_incomplete_or_blocked)`."""
    if "/mp/wappoc_appmsgcaptcha" in final_url or "当前环境异常，完成验证后即可继续访问" in raw_html:
        return "", "", "", "", True

    soup = BeautifulSoup(raw_html, "lxml")

    def meta_val(prop: str) -> str:
        tag = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
        return (tag.get("content") or "").strip() if tag else ""

    title = (
        meta_val("og:title")
        or (soup.select_one("#activity-name").get_text(" ", strip=True) if soup.select_one("#activity-name") else "")
        or (soup.title.get_text(" ", strip=True) if soup.title else "")
    )
    author = (
        (soup.select_one("#js_name").get_text(" ", strip=True) if soup.select_one("#js_name") else "")
        or meta_val("og:article:author")
        or meta_val("author")
    )

    published = ""
    ct_match = re.search(r'\bvar\s+ct\s*=\s*["\']?(\d{10})["\']?', raw_html)
    if ct_match:
        ts = int(ct_match.group(1))
        published = dt.datetime.fromtimestamp(ts, tz=dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
    elif soup.select_one("#publish_time"):
        published = soup.select_one("#publish_time").get_text(" ", strip=True)  # type: ignore[union-attr]

    content_el = soup.select_one("#js_content") or soup.select_one("#img-content")
    if content_el is None:
        # Image-note style WeChat post ("小绿书") fallback
        desc = meta_val("og:description")
        swiper_imgs = [
            m.group(1)
            for m in re.finditer(r'cdn_url\s*:\s*["\'](https?://mmbiz\.qpic\.cn/[^"\']+)["\']', raw_html)
        ]
        if title and title.lower() not in WECHAT_PLACEHOLDER_TITLES and (desc or swiper_imgs):
            parts = [desc] if desc else []
            seen = set()
            for u in swiper_imgs:
                u_clean = u.replace("\\x26amp;", "&").replace("&amp;", "&")
                if u_clean not in seen:
                    seen.add(u_clean)
                    parts.append(f"![配图]({u_clean})")
            return title, author, published, "\n\n".join(parts), False
        return title, author, published, "", True

    body_md = html_fragment_to_markdown(str(content_el), base_url=final_url)
    blocked = (
        not title
        or title.strip().lower() in WECHAT_PLACEHOLDER_TITLES
        or (len(body_md.strip()) < 30 and "![" not in body_md)
    )
    return title.strip(), author.strip(), published, body_md, blocked


def extract_wechat_article(
    url: str,
    *,
    job_id: str,
    job_dir: Path,
    home: Optional[Path] = None,
) -> ExtractorResult:
    clean_url = normalize_wechat_url(url)
    warnings: List[str] = []

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 MicroMessenger/7.0.20"
        ),
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }

    final_url = clean_url
    raw_html = ""
    try:
        with httpx.Client(follow_redirects=True, timeout=20.0, headers=headers) as client:
            resp = client.get(clean_url)
            final_url = str(resp.url)
            raw_html = resp.text
    except Exception as exc:
        warnings.append(f"HTTP 直连异常 ({exc.__class__.__name__})，尝试浏览器渲染")

    title, author, published, body_md, incomplete = _parse_wechat_html(raw_html, final_url) if raw_html else ("", "", "", "", True)

    if incomplete:
        try:
            r_url, r_html, _, _ = fetch_rendered_page(
                clean_url,
                platform="wechat",
                wait_selector="#js_content",
                settle_ms=3500,
                home=home,
            )
            final_url = r_url
            title, author, published, body_md, incomplete = _parse_wechat_html(r_html, r_url)
        except Exception as exc:
            warnings.append(f"Playwright 渲染回退失败: {exc}")

    if incomplete or not body_md.strip():
        raise ClipperError(
            "verification_required",
            "微信公众号触发环境异常验证或文章已删除/不可公开访问，未能拿到完整正文。",
            platform="wechat_mp",
            next_actions=[
                "在微信或浏览器中确认该公众号推文可正常打开（未被作者删除或设为仅关注可见）",
                "若遇微信滑块验证，可运行 `omni-clipper login wechat` 在隔离窗口通过一次验证后重试",
            ],
        )

    rewritten_md, assets, dl_warnings = download_assets_and_rewrite_markdown(
        body_md,
        page_url=final_url,
        job_dir=job_dir,
    )
    warnings.extend(dl_warnings)

    return ExtractorResult(
        job_id=job_id,
        platform="wechat_mp",
        content_kind="article",
        source_url=url,
        canonical_url=final_url,
        title=title,
        author=author,
        published_at=published,
        raw_markdown=rewritten_md,
        assets=assets,
        warnings=warnings,
        staging_dir=str(job_dir),
    )
