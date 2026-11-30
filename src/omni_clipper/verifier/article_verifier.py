"""Article & social image-note verifier preventing placeholder titles and dropped asset:// figures."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

from ..models import ClipperError, ExtractorResult


PLACEHOLDER_TITLE_PATTERNS = (
    r"^Weixin Official Accounts Platform$",
    r"^微信公众平台$",
    r"^安全验证$",
    r"^验证码$",
    r"^403 Forbidden$",
    r"^404 Not Found$",
    r"^Just a moment\.\.\.$",
    r"^知乎\s*-\s*有问题，就会有答案$",
)


def verify_article_markdown(
    result: ExtractorResult,
    markdown_body: str,
    *,
    title: str,
    allow_missing_assets: bool = False,
) -> Tuple[str, Dict[str, Any]]:
    """
    Validate cleaned article / social-note Markdown before saving:
    1. Reject empty body or anti-bot placeholder titles.
    2. Ensure every content/carousel image (`asset://img_XX.ext`) staged during extraction
       is still referenced in `markdown_body` (unless `allow_missing_assets=True`).
    3. If OCR text was delegatable or local, report asset count & preservation status.
    """
    clean_title = (title or result.title or "").strip()
    if not clean_title:
        raise ClipperError("empty_title", "笔记标题不能为空。")
    for pat in PLACEHOLDER_TITLE_PATTERNS:
        if re.search(pat, clean_title, re.IGNORECASE):
            raise ClipperError(
                "placeholder_title_detected",
                f"检测到风控或占位标题 {clean_title!r}，请勿归档错误拦截页。",
                platform=result.platform,
            )

    body = (markdown_body or "").strip()
    if len(body) < 20:
        raise ClipperError(
            "article_body_too_short",
            f"提交的正文过短（仅 {len(body)} 字符），请保留完整的摘要与纯净原文正文。",
            platform=result.platform,
        )

    # Required content assets: inline figures ("image") and carousel slides ("carousel")
    # Cover images ("cover") for videos/podcasts are optional unless embedded in raw_markdown.
    required_assets = [
        a
        for a in result.assets
        if a.kind in ("image", "carousel")
        and Path(a.local_path).is_file()
        and (a.placeholder in (result.raw_markdown or "") or a.kind == "carousel")
    ]

    missing_placeholders: List[str] = []
    for asset in required_assets:
        if asset.placeholder not in body:
            missing_placeholders.append(f"![{asset.alt or asset.asset_id}]({asset.placeholder})")

    if missing_placeholders and not allow_missing_assets:
        preview = ", ".join(missing_placeholders[:8])
        more = f" 等共 {len(missing_placeholders)} 张" if len(missing_placeholders) > 8 else ""
        raise ClipperError(
            "missing_article_assets",
            f"正文中遗漏了原帖插图占位符：{preview}{more}。请原样保留所有 `asset://img_XX.ext` 图片标记后重新调用 clipper_save。",
            platform=result.platform,
            details={"missing_assets": missing_placeholders},
        )

    # Ensure top heading exists if body starts directly with summary text
    if not re.match(r"^#{1,2}\s+\S+", body):
        body = f"# {clean_title}\n\n{body}"

    return body + "\n", {
        "mode": "article",
        "verified": True,
        "total_assets": len(result.assets),
        "preserved_required_assets": len(required_assets) - len(missing_placeholders),
        "missing_assets": len(missing_placeholders),
    }
