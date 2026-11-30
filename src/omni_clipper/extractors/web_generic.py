"""Generic web page & Bilibili Opus column extractor (Readability density + Playwright SPA fallback)."""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Tuple

import httpx
from bs4 import BeautifulSoup

from ..browser_profile import fetch_rendered_page
from ..models import ClipperError, ExtractorResult
from ..staging import DEFAULT_DESKTOP_UA, download_assets_and_rewrite_markdown
from .html_to_md import html_fragment_to_markdown, select_main_article_html


def _extract_web_metadata_and_md(raw_html: str, page_url: str) -> Tuple[str, str, str, str, bool]:
    """Return `(title, author, published_at, markdown, looks_like_empty_spa)`."""
    soup = BeautifulSoup(raw_html, "lxml")

    def meta_val(*names: str) -> str:
        for n in names:
            tag = soup.find("meta", attrs={"property": n}) or soup.find("meta", attrs={"name": n})
            if tag and (tag.get("content") or "").strip():
                return str(tag.get("content")).strip()
        return ""

    h1 = soup.find("h1")
    title = (
        meta_val("og:title", "twitter:title")
        or (h1.get_text(" ", strip=True) if h1 else "")
        or (soup.title.get_text(" ", strip=True) if soup.title else "")
    )
    author = meta_val("author", "article:author", "twitter:creator")
    published = meta_val("article:published_time", "pubdate", "date")[:10]
    if not published:
        t_el = soup.find("time")
        if t_el and (t_el.get("datetime") or t_el.get_text(strip=True)):
            published = str(t_el.get("datetime") or t_el.get_text(strip=True))[:10]

    main_html = select_main_article_html(
        soup,
        selectors=[
            ".opus-module-content",  # Bilibili Opus column
            ".article-holder",       # Bilibili /cv/ column
            "#content_views",        # CSDN
            ".markdown-body",        # GitHub / docs
            "article",
        ],
    )
    md = html_fragment_to_markdown(main_html, base_url=page_url)
    has_spa_mount = bool(soup.select_one("#app, #root, #__next, #__nuxt")) and len(soup.find_all("script")) >= 3
    is_empty_spa = len(md.strip()) < 80 and has_spa_mount
    return title.strip(), author.strip(), published.strip(), md, is_empty_spa


def extract_web_page(
    url: str,
    *,
    job_id: str,
    job_dir: Path,
    platform_label: str = "web",
    home: Optional[Path] = None,
) -> ExtractorResult:
    warnings: List[str] = []
    final_url = url
    raw_html = ""

    try:
        with httpx.Client(
            follow_redirects=True,
            timeout=25.0,
            headers={"User-Agent": DEFAULT_DESKTOP_UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
        ) as client:
            resp = client.get(url)
            final_url = str(resp.url)
            if resp.status_code < 400:
                raw_html = resp.text
            else:
                warnings.append(f"网页 HTTP 状态码 {resp.status_code}，尝试浏览器渲染")
    except Exception as exc:
        warnings.append(f"网页 HTTP 请求异常 ({exc.__class__.__name__})，尝试浏览器渲染")

    title, author, published, body_md, need_render = (
        _extract_web_metadata_and_md(raw_html, final_url) if raw_html else ("", "", "", "", True)
    )

    if need_render or not body_md.strip():
        try:
            r_url, r_html, _, _ = fetch_rendered_page(url, settle_ms=3000, use_saved_profile=False, home=home)
            final_url = r_url
            r_title, r_author, r_pub, r_md, _ = _extract_web_metadata_and_md(r_html, r_url)
            if len(r_md.strip()) > len(body_md.strip()):
                title, author, published, body_md = r_title or title, r_author or author, r_pub or published, r_md
        except Exception as exc:
            warnings.append(f"网页 Playwright 渲染回退失败: {exc}")

    if not body_md.strip():
        raise ClipperError(
            "empty_web_content",
            f"未能从网页提取到有效正文内容: {url}",
            platform=platform_label,
            next_actions=["确认该网页无需登录或付费墙即可在浏览器公开阅读"],
        )

    rewritten_md, assets, dl_warns = download_assets_and_rewrite_markdown(
        body_md,
        page_url=final_url,
        job_dir=job_dir,
    )
    warnings.extend(dl_warns)

    return ExtractorResult(
        job_id=job_id,
        platform=platform_label,
        content_kind="article",
        source_url=url,
        canonical_url=final_url,
        title=title or final_url,
        author=author,
        published_at=published,
        raw_markdown=rewritten_md,
        assets=assets,
        warnings=warnings,
        staging_dir=str(job_dir),
    )
