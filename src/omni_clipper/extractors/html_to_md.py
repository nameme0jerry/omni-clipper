"""Self-contained semantic HTML-to-Markdown converter with lazy-image & inline-figure protection."""

from __future__ import annotations

import re
import urllib.parse
from typing import List, Optional

from bs4 import BeautifulSoup, Comment, NavigableString, Tag


DROP_TAGS = {"script", "style", "noscript", "iframe", "canvas", "svg", "form", "button", "input", "select", "textarea"}
BLOCK_NOISE_SELECTORS = (
    "nav",
    "footer",
    ".qr_code_pc_outer",
    ".rich_media_tool",
    ".wx_profile_card_inner",
    ".js_tags",
    "#js_pc_qr_code",
    "#js_profile_qrcode",
)


def resolve_lazy_img_url(img: Tag, base_url: str = "") -> str:
    """Extract the real full-res image URL from WeChat/Zhihu/Weibo/web lazy attributes."""
    for attr in ("data-actualsrc", "data-original", "data-src", "data-lazy-src", "src"):
        val = (img.get(attr) or "").strip()
        if val and not val.startswith(("data:", "javascript:", "about:")):
            if val.startswith("//"):
                val = "https:" + val
            elif base_url and not val.startswith(("http://", "https://")):
                val = urllib.parse.urljoin(base_url, val)
            if val.startswith(("http://", "https://")):
                return val
    return ""


def _detect_code_lang(node: Tag) -> str:
    classes: List[str] = []
    for cand in [node, node.find("code")]:
        if isinstance(cand, Tag):
            cls = cand.get("class")
            if isinstance(cls, list):
                classes.extend(str(x) for x in cls)
            elif isinstance(cls, str):
                classes.extend(cls.split())
    for c in classes:
        m = re.match(r"^(?:language-|lang-|brush:)([A-Za-z0-9_+#-]+)$", c, re.IGNORECASE)
        if m:
            return m.group(1).lower()
    return ""


def html_fragment_to_markdown(html: str, *, base_url: str = "") -> str:
    """Convert an HTML article container into clean GitHub-Flavored Markdown without losing inline images."""
    if not html or not html.strip():
        return ""

    soup = BeautifulSoup(html, "lxml")
    for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()
    for tag_name in DROP_TAGS:
        for t in soup.find_all(tag_name):
            t.decompose()
    for sel in BLOCK_NOISE_SELECTORS:
        for t in soup.select(sel):
            t.decompose()

    # Replace Zhihu/Medium <noscript><img .../></noscript> patterns beforehand if any slipped in,
    # and deduplicate adjacent duplicate <img>/<figure> wrappers.
    root = soup.body or soup

    def render_inline(node: object) -> str:
        if isinstance(node, NavigableString):
            txt = str(node)
            return re.sub(r"[ \t\r\f\v]+", " ", txt.replace("\u00a0", " ").replace("\u200b", ""))
        if not isinstance(node, Tag):
            return ""
        style = (node.get("style") or "").lower().replace(" ", "")
        if "display:none" in style or "visibility:hidden" in style:
            return ""
        name = node.name.lower()
        if name == "br":
            return "\n"
        if name == "img":
            url = resolve_lazy_img_url(node, base_url)
            if not url:
                return ""
            alt = (node.get("alt") or node.get("data-caption") or "").strip()
            alt = re.sub(r"[\[\]\r\n]+", " ", alt).strip()
            return f"\n\n![{alt}]({url})\n\n"
        if name in ("strong", "b"):
            inner = render_children_inline(node).strip()
            return f"**{inner}**" if inner else ""
        if name in ("em", "i"):
            inner = render_children_inline(node).strip()
            return f"*{inner}*" if inner else ""
        if name in ("del", "s", "strike"):
            inner = render_children_inline(node).strip()
            return f"~~{inner}~~" if inner else ""
        if name == "code" and (not node.parent or node.parent.name.lower() != "pre"):
            inner = node.get_text().strip()
            if not inner:
                return ""
            tick = "``" if "`" in inner else "`"
            return f"{tick}{inner}{tick}"
        if name == "a":
            href = (node.get("href") or "").strip()
            inner = render_children_inline(node).strip()
            if not href or href.startswith(("javascript:", "#")):
                return inner
            if href.startswith("//"):
                href = "https:" + href
            elif base_url and not href.startswith(("http://", "https://", "mailto:")):
                href = urllib.parse.urljoin(base_url, href)
            if not inner:
                return href
            return f"[{inner}]({href})"
        return render_children_inline(node)

    def render_children_inline(parent: Tag) -> str:
        return "".join(render_inline(ch) for ch in parent.children)

    def render_table(table: Tag) -> str:
        rows: List[List[str]] = []
        for tr in table.find_all("tr"):
            cells = tr.find_all(["th", "td"])
            if not cells:
                continue
            row = [
                re.sub(r"\s+", " ", render_children_inline(c)).strip().replace("|", "\\|")
                for c in cells
            ]
            rows.append(row)
        if not rows:
            return ""
        width = max(len(r) for r in rows)
        norm = [r + [""] * (width - len(r)) for r in rows]
        lines = [
            "| " + " | ".join(norm[0]) + " |",
            "| " + " | ".join(["---"] * width) + " |",
        ]
        for r in norm[1:]:
            lines.append("| " + " | ".join(r) + " |")
        return "\n\n" + "\n".join(lines) + "\n\n"

    def render_list(lst: Tag, depth: int = 0) -> str:
        ordered = lst.name.lower() == "ol"
        out_lines: List[str] = []
        idx = 1
        for child in lst.find_all("li", recursive=False):
            prefix = f"{'  ' * depth}{idx}. " if ordered else f"{'  ' * depth}- "
            idx += 1
            nested_lists = child.find_all(["ul", "ol"], recursive=False)
            for nl in nested_lists:
                nl.extract()
            item_text = re.sub(r"\n{2,}", "\n", render_block_children(child).strip())
            if item_text:
                first, *rest = item_text.splitlines()
                out_lines.append(prefix + first)
                for rline in rest:
                    out_lines.append(("  " * (depth + 1)) + rline)
            for nl in nested_lists:
                sub = render_list(nl, depth + 1).strip("\n")
                if sub:
                    out_lines.append(sub)
        return "\n\n" + "\n".join(out_lines) + "\n\n" if out_lines else ""

    def render_block(node: object) -> str:
        if isinstance(node, NavigableString):
            txt = str(node).strip()
            return txt if txt else ""
        if not isinstance(node, Tag):
            return ""
        style = (node.get("style") or "").lower().replace(" ", "")
        if "display:none" in style or "visibility:hidden" in style:
            return ""
        name = node.name.lower()
        if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
            level = int(name[1])
            txt = re.sub(r"\s+", " ", render_children_inline(node)).strip()
            return f"\n\n{'#' * level} {txt}\n\n" if txt else ""
        if name == "pre":
            lang = _detect_code_lang(node)
            # Preserve line breaks inside <pre> (WeChat code blocks often use <br> inside <code>)
            for br in node.find_all("br"):
                br.replace_with("\n")
            code_txt = node.get_text().strip("\n")
            if not code_txt.strip():
                return ""
            fence = "~~~~" if "```" in code_txt else "```"
            return f"\n\n{fence}{lang}\n{code_txt}\n{fence}\n\n"
        if name == "blockquote":
            inner = render_block_children(node).strip()
            if not inner:
                return ""
            quoted = "\n".join(f"> {line}" if line.strip() else ">" for line in inner.splitlines())
            return f"\n\n{quoted}\n\n"
        if name in ("ul", "ol"):
            return render_list(node, 0)
        if name == "table":
            return render_table(node)
        if name == "hr":
            return "\n\n---\n\n"
        if name == "figure":
            imgs = [render_inline(im) for im in node.find_all("img")]
            cap_tag = node.find("figcaption")
            cap = cap_tag.get_text(" ", strip=True) if cap_tag else ""
            body = "".join(imgs).strip()
            if body and cap:
                return f"\n\n{body}\n*{cap}*\n\n"
            return f"\n\n{body}\n\n" if body else ""
        if name == "img":
            return render_inline(node)
        if name == "p":
            txt = render_children_inline(node).strip()
            return f"\n\n{txt}\n\n" if txt else ""
        # Generic container (div, section, article, main, span)
        has_block_child = any(
            isinstance(c, Tag) and c.name.lower() in ("p", "div", "section", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "blockquote", "ul", "ol", "table", "figure", "hr")
            for c in node.children
        )
        if has_block_child:
            return render_block_children(node)
        txt = render_children_inline(node).strip()
        return f"\n\n{txt}\n\n" if txt else ""

    def render_block_children(parent: Tag) -> str:
        parts = [render_block(ch) for ch in parent.children]
        return "".join(parts)

    md = render_block_children(root)
    lines = [line.rstrip() for line in md.splitlines()]
    normalized = "\n".join(lines)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized).strip()
    return normalized


def select_main_article_html(soup: BeautifulSoup, selectors: Optional[List[str]] = None) -> str:
    """Pick the best content container by explicit selectors first, then Readability-style text density."""
    for sel in selectors or []:
        hit = soup.select_one(sel)
        if hit and (len(hit.get_text(strip=True)) >= 40 or hit.find("img")):
            return str(hit)

    for fallback_sel in ("article", '[role="main"]', "main", ".post-content", ".article-content", ".entry-content", "#content"):
        hit = soup.select_one(fallback_sel)
        if hit and len(hit.get_text(strip=True)) >= 120:
            return str(hit)

    # Density fallback across candidate containers
    best_node: Optional[Tag] = None
    best_score = 0.0
    for cand in soup.find_all(["div", "section"]):
        txt_len = len(cand.get_text(strip=True))
        if txt_len < 120:
            continue
        link_txt_len = sum(len(a.get_text(strip=True)) for a in cand.find_all("a"))
        link_density = link_txt_len / max(1, txt_len)
        if link_density > 0.55:
            continue
        p_count = len(cand.find_all("p"))
        score = txt_len * (1.0 - link_density) + p_count * 45.0
        if score > best_score:
            best_score = score
            best_node = cand

    if best_node is not None:
        return str(best_node)
    return str(soup.body or soup)
