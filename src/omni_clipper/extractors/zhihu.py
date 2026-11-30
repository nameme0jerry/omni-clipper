"""Zhihu answer, question, and Zhuanlan column article extractor."""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from bs4 import BeautifulSoup

from ..browser_profile import fetch_rendered_page, has_saved_profile
from ..models import ClipperError, ExtractorResult
from ..staging import DEFAULT_DESKTOP_UA, download_assets_and_rewrite_markdown
from .html_to_md import html_fragment_to_markdown


def _parse_zhihu_target(url: str) -> Tuple[str, Optional[str], Optional[str]]:
    """Return `(kind, primary_id, answer_id)` where kind is `answer` | `article` | `question`."""
    m_ans = re.search(r"zhihu\.com/question/(\d+)/answer/(\d+)", url)
    if m_ans:
        return "answer", m_ans.group(1), m_ans.group(2)
    m_col = re.search(r"zhuanlan\.zhihu\.com/p/(\d+)", url)
    if m_col:
        return "article", m_col.group(1), None
    m_q = re.search(r"zhihu\.com/question/(\d+)", url)
    if m_q:
        return "question", m_q.group(1), None
    return "article", None, None


def _fmt_epoch_day(val: Any) -> str:
    if isinstance(val, (int, float)) and val > 0:
        return dt.datetime.fromtimestamp(float(val), tz=dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
    return ""


def _parse_zhihu_html(raw_html: str, url: str) -> Optional[Tuple[str, str, str, str]]:
    """Extract `(title, author, published_at, markdown)` from Zhihu SSR `js-initialData` or rendered DOM."""
    if not raw_html or "安全验证" in raw_html[:1500]:
        return None
    soup = BeautifulSoup(raw_html, "lxml")
    kind, primary_id, answer_id = _parse_zhihu_target(url)

    init_script = soup.find("script", attrs={"id": "js-initialData"})
    if init_script and init_script.string:
        try:
            data = json.loads(init_script.string)
            entities = (data.get("initialState") or {}).get("entities") or {}
            if kind == "answer" and answer_id:
                ans = (entities.get("answers") or {}).get(str(answer_id))
                if isinstance(ans, dict) and ans.get("content"):
                    q_title = ((ans.get("question") or {}).get("title")) or "知乎回答"
                    author = ((ans.get("author") or {}).get("name")) or ""
                    pub = _fmt_epoch_day(ans.get("updatedTime") or ans.get("createdTime"))
                    md = html_fragment_to_markdown(str(ans["content"]), base_url=url)
                    if md.strip():
                        return str(q_title), str(author), pub, md
            elif kind == "article" and primary_id:
                art = (entities.get("articles") or {}).get(str(primary_id))
                if isinstance(art, dict) and art.get("content"):
                    title = art.get("title") or "知乎专栏文章"
                    author = ((art.get("author") or {}).get("name")) or ""
                    pub = _fmt_epoch_day(art.get("updated") or art.get("created"))
                    head_img = art.get("imageUrl") or art.get("titleImage") or ""
                    md = html_fragment_to_markdown(str(art["content"]), base_url=url)
                    if head_img and head_img not in md:
                        md = f"![题图]({head_img})\n\n{md}"
                    if md.strip():
                        return str(title), str(author), pub, md
            elif kind == "question" and primary_id:
                answers = entities.get("answers") or {}
                q_obj = (entities.get("questions") or {}).get(str(primary_id)) or {}
                q_title = q_obj.get("title") or "知乎问题精选回答"
                q_detail = html_fragment_to_markdown(str(q_obj.get("detail") or ""), base_url=url)
                parts = [f"### 问题描述\n\n{q_detail}"] if q_detail.strip() else []
                for ans in list(answers.values())[:3]:
                    if isinstance(ans, dict) and ans.get("content"):
                        a_name = ((ans.get("author") or {}).get("name")) or "匿名答主"
                        a_md = html_fragment_to_markdown(str(ans["content"]), base_url=url)
                        parts.append(f"## 回答：{a_name}\n\n{a_md}")
                if parts:
                    return str(q_title), "", _fmt_epoch_day(q_obj.get("created")), "\n\n---\n\n".join(parts)
        except Exception:
            pass

    # Rendered DOM fallback
    title_el = soup.select_one("h1.Post-Title, h1.QuestionHeader-title, h1")
    title = title_el.get_text(" ", strip=True) if title_el else ""
    if not title or title in ("知乎 - 有问题，就会有答案", "安全验证 - 知乎"):
        return None
    author_el = soup.select_one(".AuthorInfo-name, .UserLink-link")
    author = author_el.get_text(" ", strip=True) if author_el else ""
    rich = soup.select_one(".Post-RichTextContainer, .RichContent-inner .RichText, .RichText")
    if not rich:
        return None
    md = html_fragment_to_markdown(str(rich), base_url=url)
    if len(md.strip()) < 20:
        return None
    return title, author, "", md


def extract_zhihu(
    url: str,
    *,
    job_id: str,
    job_dir: Path,
    home: Optional[Path] = None,
) -> ExtractorResult:
    warnings: List[str] = []
    parsed: Optional[Tuple[str, str, str, str]] = None
    cookies: Optional[Dict[str, str]] = None
    final_url = url

    try:
        with httpx.Client(
            follow_redirects=True,
            timeout=20.0,
            headers={"User-Agent": DEFAULT_DESKTOP_UA, "Accept-Language": "zh-CN,zh;q=0.9"},
        ) as client:
            resp = client.get(url)
            final_url = str(resp.url)
            if resp.status_code == 200:
                parsed = _parse_zhihu_html(resp.text, final_url)
    except Exception as exc:
        warnings.append(f"知乎直连异常 ({exc.__class__.__name__})")

    if parsed is None:
        try:
            r_url, r_html, jar, _ = fetch_rendered_page(
                url,
                platform="zhihu",
                wait_selector=".RichText, .Post-RichTextContainer",
                settle_ms=3000,
                use_saved_profile=has_saved_profile("zhihu", home),
                home=home,
            )
            final_url = r_url
            cookies = jar
            parsed = _parse_zhihu_html(r_html, r_url)
        except Exception as exc:
            warnings.append(f"知乎浏览器渲染异常: {exc}")

    if parsed is None:
        raise ClipperError(
            "auth_required",
            "知乎触发登录墙或安全验证（40362/403），未获取到正文内容。",
            platform="zhihu",
            next_actions=[
                "在终端运行 `omni-clipper login zhihu` 在隔离窗口登录一次知乎后重试",
            ],
        )

    title, author, published, body_md = parsed
    rewritten_md, assets, dl_warns = download_assets_and_rewrite_markdown(
        body_md,
        page_url=final_url,
        job_dir=job_dir,
        cookies=cookies,
    )
    warnings.extend(dl_warns)

    return ExtractorResult(
        job_id=job_id,
        platform="zhihu",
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
