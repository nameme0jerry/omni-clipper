"""Weibo post extractor (supports longtext expansion, retweeted source post, and nine-grid images)."""

from __future__ import annotations

import datetime as dt
import email.utils
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from bs4 import BeautifulSoup

from ..browser_profile import fetch_rendered_page, has_saved_profile
from ..models import ClipperError, ExtractorResult
from ..staging import download_assets_and_rewrite_markdown


MOBILE_WEIBO_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 Weibo (iPhone15,2__weibo__14.2.0__iphone__os17.0)"
)


def extract_weibo_id(url: str) -> Optional[str]:
    for pat in (
        r"m\.weibo\.cn/(?:detail|status)/([A-Za-z0-9]+)",
        r"weibo\.com/\d+/([A-Za-z0-9]+)",
        r"weibo\.com/detail/(\d+)",
        r"weibo\.cn/detail/([A-Za-z0-9]+)",
    ):
        m = re.search(pat, url)
        if m:
            return m.group(1)
    return None


def _clean_weibo_html_text(raw: str) -> str:
    if not raw:
        return ""
    soup = BeautifulSoup(raw, "lxml")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for a in soup.find_all("a"):
        href = (a.get("href") or "").strip()
        txt = a.get_text()
        if href.startswith(("http://", "https://")) and "weibo.cn/sinaurl" not in href and not txt.startswith(("#", "@")):
            a.replace_with(f"[{txt}]({href})")
        else:
            a.replace_with(txt)
    txt = soup.get_text()
    return re.sub(r"\n{3,}", "\n\n", txt).strip()


def _parse_weibo_created_at(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return ""
    try:
        parsed = email.utils.parsedate_to_datetime(raw.strip())
        return parsed.astimezone(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
    except Exception:
        return raw.strip()[:10]


def _extract_pics_from_status(status: Dict[str, Any]) -> List[str]:
    urls: List[str] = []
    pics = status.get("pics")
    if isinstance(pics, list):
        for p in pics:
            if isinstance(p, dict):
                large = p.get("large") if isinstance(p.get("large"), dict) else {}
                u = large.get("url") or p.get("url")
                if isinstance(u, str) and u.startswith("http"):
                    urls.append(u)
    pic_infos = status.get("pic_infos")
    if isinstance(pic_infos, dict) and not urls:
        for info in pic_infos.values():
            if isinstance(info, dict):
                largest = info.get("largest") or info.get("original") or info.get("bmiddle") or {}
                u = largest.get("url") if isinstance(largest, dict) else None
                if isinstance(u, str) and u.startswith("http"):
                    urls.append(u)
    return urls


def _format_status_payload(status: Dict[str, Any]) -> Tuple[str, str, str, str, List[Tuple[str, str, str]]]:
    user = status.get("user") if isinstance(status.get("user"), dict) else {}
    author = str(user.get("screen_name") or "").strip()
    published = _parse_weibo_created_at(status.get("created_at"))

    long_obj = status.get("longText") if isinstance(status.get("longText"), dict) else {}
    raw_text = (
        long_obj.get("longTextContent")
        or status.get("longTextContent")
        or status.get("text_raw")
        or _clean_weibo_html_text(str(status.get("text") or ""))
    )
    body = str(raw_text).strip()
    pics = _extract_pics_from_status(status)

    rt = status.get("retweeted_status")
    if isinstance(rt, dict):
        rt_user = ((rt.get("user") or {}).get("screen_name")) if isinstance(rt.get("user"), dict) else ""
        rt_long = rt.get("longText") if isinstance(rt.get("longText"), dict) else {}
        rt_text = (
            rt_long.get("longTextContent")
            or rt.get("text_raw")
            or _clean_weibo_html_text(str(rt.get("text") or ""))
        )
        if rt_text:
            quoted = "\n".join(f"> {ln}" if ln.strip() else ">" for ln in str(rt_text).strip().splitlines())
            header = f"> **转发 @{rt_user}：**\n" if rt_user else "> **转发原博：**\n"
            body = f"{body}\n\n{header}{quoted}".strip()
        for u in _extract_pics_from_status(rt):
            if u not in pics:
                pics.append(u)

    first_line = next((ln.strip() for ln in body.splitlines() if ln.strip()), "")
    title_seed = re.sub(r"[#*`>\[\]]+", "", first_line)[:36].strip()
    title = f"{author}：{title_seed}" if author and title_seed else (title_seed or "微博动态")

    extra_imgs = [(u, f"微博配图 {i + 1}", "image") for i, u in enumerate(pics)]
    md_with_imgs = body
    if pics:
        img_lines = "\n\n".join(f"![微博配图 {i + 1}]({u})" for i, u in enumerate(pics))
        md_with_imgs = f"{body}\n\n{img_lines}".strip()
    return title, author, published, md_with_imgs, extra_imgs


def extract_weibo(
    url: str,
    *,
    job_id: str,
    job_dir: Path,
    home: Optional[Path] = None,
) -> ExtractorResult:
    post_id = extract_weibo_id(url)
    if not post_id:
        raise ClipperError("invalid_weibo_url", f"无法从微博链接中解析博文 ID: {url}", platform="weibo")

    warnings: List[str] = []
    status_obj: Optional[Dict[str, Any]] = None
    cookies: Optional[Dict[str, str]] = None

    # Tier 1: m.weibo.cn mobile SSR $render_data (works for many public posts without desktop visitor wall)
    try:
        m_url = f"https://m.weibo.cn/detail/{post_id}"
        with httpx.Client(
            follow_redirects=True,
            timeout=20.0,
            headers={"User-Agent": MOBILE_WEIBO_UA, "Referer": "https://m.weibo.cn/"},
        ) as client:
            resp = client.get(m_url)
            if resp.status_code == 200:
                m = re.search(r"\$render_data\s*=\s*(\[\{.*?\}\])\[0\]", resp.text, re.DOTALL)
                if m:
                    arr = json.loads(m.group(1))
                    if isinstance(arr, list) and arr and isinstance(arr[0], dict):
                        cand = arr[0].get("status")
                        if isinstance(cand, dict):
                            status_obj = cand
    except Exception as exc:
        warnings.append(f"微博移动端接口直连受限 ({exc.__class__.__name__})")

    # Tier 2: Isolated Playwright Weibo profile + Ajax longtext expansion
    if status_obj is None and has_saved_profile("weibo", home):
        js_eval = f"""
        async () => {{
            const resp = await fetch('/ajax/statuses/show?id=' + encodeURIComponent({json.dumps(post_id)}), {{credentials: 'include'}});
            if (!resp.ok) return null;
            const s = await resp.json();
            if (s && (s.isLongText || s.is_long_text) && s.idstr) {{
                try {{
                    const lt = await fetch('/ajax/statuses/longtext?id=' + encodeURIComponent(s.idstr), {{credentials: 'include'}});
                    if (lt.ok) {{
                        const ltJson = await lt.json();
                        if (ltJson && ltJson.data && ltJson.data.longTextContent) {{
                            s.longTextContent = ltJson.data.longTextContent;
                        }}
                    }}
                }} catch (e) {{}}
            }}
            return s;
        }}
        """
        try:
            _, _, jar, ajax_data = fetch_rendered_page(
                "https://weibo.com/",
                platform="weibo",
                settle_ms=2000,
                evaluate_js=js_eval,
                home=home,
            )
            cookies = jar
            if isinstance(ajax_data, dict) and (ajax_data.get("text") or ajax_data.get("text_raw")):
                status_obj = ajax_data
        except Exception as exc:
            warnings.append(f"微博隔离会话读取失败: {exc}")

    if status_obj is None:
        raise ClipperError(
            "auth_required",
            "微博触发访客系统限制（Sina Visitor System）或需登录查看全文。",
            platform="weibo",
            next_actions=[
                "在终端运行 `omni-clipper login weibo` 扫码登录一次隔离会话后重试",
            ],
        )

    title, author, published, md_raw, extra_imgs = _format_status_payload(status_obj)
    rewritten_md, assets, dl_warns = download_assets_and_rewrite_markdown(
        md_raw,
        page_url="https://weibo.com/",
        job_dir=job_dir,
        extra_urls=extra_imgs,
        cookies=cookies,
    )
    warnings.extend(dl_warns)

    return ExtractorResult(
        job_id=job_id,
        platform="weibo",
        content_kind="article",
        source_url=url,
        canonical_url=url,
        title=title,
        author=author,
        published_at=published,
        raw_markdown=rewritten_md,
        assets=assets,
        warnings=warnings,
        staging_dir=str(job_dir),
    )
