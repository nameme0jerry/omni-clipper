"""Notion sink: Official Notion REST API (`2022-06-28`) with native local image `file_uploads` & block batching."""

from __future__ import annotations

import mimetypes
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from ..config import ClipperConfig
from ..models import AssetItem, ClipperError, ExtractorResult
from .feishu_sink import PLATFORM_DISPLAY_NAMES


NOTION_API_BASE = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"
MAX_RICH_TEXT_LEN = 1900


def extract_notion_id(raw: Optional[str]) -> str:
    """Extract a 32-hex Notion Page/Database UUID from either a bare ID or a pasted Notion URL."""
    s = (raw or "").strip()
    if not s:
        return ""
    # Strip query string / fragment if URL
    base = s.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    # Match UUID with hyphens
    m_uuid = re.search(r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})", base)
    if m_uuid:
        return m_uuid.group(1).lower()
    # Match trailing 32-hex in Notion URLs (e.g. .../My-Page-1234567890abcdef1234567890abcdef)
    m_hex = re.search(r"([0-9a-fA-F]{32})$", base.replace("-", ""))
    if m_hex:
        h = m_hex.group(1).lower()
        return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"
    return s


def _notion_headers(api_key: str, *, json_body: bool = True) -> Dict[str, str]:
    hdrs = {
        "Authorization": f"Bearer {api_key}",
        "Notion-Version": NOTION_VERSION,
    }
    if json_body:
        hdrs["Content-Type"] = "application/json"
    return hdrs


def _require_notion_key(cfg: ClipperConfig) -> str:
    key = cfg.resolved_notion_api_key()
    if not key:
        raise ClipperError(
            "notion_not_configured",
            "尚未配置 Notion Integration API Key（notion_api_key）。",
            platform="notion",
            next_actions=[
                "1. 打开 https://www.notion.so/profile/integrations 创建 Internal Integration 获取 Secret（ntn_...）",
                "2. 在目标 Notion 页面或数据库右上角『... -> Connections』中授权连接该 Integration",
                '3. 运行：omni-clipper config set --notion-api-key "ntn_xxx" --notion-parent-id "<页面或数据库链接>"',
            ],
        )
    return key


def check_notion_status(cfg: ClipperConfig) -> Dict[str, Any]:
    key = cfg.resolved_notion_api_key()
    parent = extract_notion_id(cfg.notion_default_parent_id)
    if not key:
        return {"configured": False, "authenticated": False, "default_parent_id": parent or None}
    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.get(f"{NOTION_API_BASE}/users/me", headers=_notion_headers(key))
            if resp.status_code == 200:
                me = resp.json()
                return {
                    "configured": True,
                    "authenticated": True,
                    "bot_name": me.get("name"),
                    "default_parent_id": parent or None,
                }
            return {
                "configured": True,
                "authenticated": False,
                "default_parent_id": parent or None,
                "note": f"HTTP {resp.status_code}: {resp.text[:160]}",
            }
    except Exception as exc:
        return {"configured": True, "authenticated": False, "default_parent_id": parent or None, "note": str(exc)}


def _extract_notion_title(item: Dict[str, Any]) -> str:
    obj_type = item.get("object")
    if obj_type == "database":
        arr = item.get("title") or []
        return "".join(x.get("plain_text", "") for x in arr if isinstance(x, dict)).strip() or "Untitled Database"
    props = item.get("properties") if isinstance(item.get("properties"), dict) else {}
    for prop in props.values():
        if isinstance(prop, dict) and prop.get("type") == "title":
            arr = prop.get("title") or []
            txt = "".join(x.get("plain_text", "") for x in arr if isinstance(x, dict)).strip()
            if txt:
                return txt
    return "Untitled Page"


def list_notion_destinations(cfg: ClipperConfig, *, query: Optional[str] = None) -> Dict[str, Any]:
    """Search accessible Notion Pages and Databases shared with the user's Integration."""
    key = _require_notion_key(cfg)
    body: Dict[str, Any] = {"page_size": 30}
    if query and query.strip():
        body["query"] = query.strip()

    with httpx.Client(timeout=20.0) as client:
        resp = client.post(f"{NOTION_API_BASE}/search", headers=_notion_headers(key), json=body)
        if resp.status_code != 200:
            raise ClipperError(
                "notion_api_error",
                f"查询 Notion 页面/数据库失败 (HTTP {resp.status_code}): {resp.text[:240]}",
                platform="notion",
            )
        data = resp.json()

    items = []
    for r in data.get("results") or []:
        if not isinstance(r, dict) or r.get("archived"):
            continue
        items.append(
            {
                "id": r.get("id"),
                "object": r.get("object"),  # "page" | "database"
                "title": _extract_notion_title(r),
                "url": r.get("url"),
            }
        )
    return {
        "default_parent_id": extract_notion_id(cfg.notion_default_parent_id) or None,
        "items": items,
    }


def _parse_inline_rich_text(text: str) -> List[Dict[str, Any]]:
    """Convert inline Markdown (`**bold**`, `` `code` ``, `[label](http...)`) into Notion `rich_text` array."""
    if not text:
        return []
    token_re = re.compile(r"(\*\*[^*\n]+\*\*|`[^`\n]+`|\[[^\]]+\]\(https?://[^\s)]+\))")
    spans: List[Dict[str, Any]] = []

    def _append_plain(chunk: str, *, bold: bool = False, code: bool = False, link: Optional[str] = None) -> None:
        if not chunk:
            return
        for start in range(0, len(chunk), MAX_RICH_TEXT_LEN):
            piece = chunk[start : start + MAX_RICH_TEXT_LEN]
            txt_obj: Dict[str, Any] = {"content": piece}
            if link:
                txt_obj["link"] = {"url": link}
            node: Dict[str, Any] = {"type": "text", "text": txt_obj}
            if bold or code:
                node["annotations"] = {"bold": bold, "code": code}
            spans.append(node)

    pos = 0
    for m in token_re.finditer(text):
        if m.start() > pos:
            _append_plain(text[pos : m.start()])
        tok = m.group(0)
        if tok.startswith("**") and tok.endswith("**"):
            _append_plain(tok[2:-2], bold=True)
        elif tok.startswith("`") and tok.endswith("`"):
            _append_plain(tok[1:-1], code=True)
        elif tok.startswith("["):
            lm = re.match(r"^\[([^\]]+)\]\((https?://[^\s)]+)\)$", tok)
            if lm:
                _append_plain(lm.group(1), link=lm.group(2))
            else:
                _append_plain(tok)
        pos = m.end()
    if pos < len(text):
        _append_plain(text[pos:])
    return spans or [{"type": "text", "text": {"content": ""}}]


def _upload_local_image_to_notion(client: httpx.Client, api_key: str, asset: AssetItem) -> Optional[str]:
    """Upload a local image (<20MB) via Notion's official 2-step `/v1/file_uploads` endpoint."""
    src = Path(asset.local_path)
    if not src.is_file() or src.stat().st_size > 19 * 1024 * 1024:
        return None
    mime = mimetypes.guess_type(src.name)[0] or "image/jpeg"
    try:
        init_resp = client.post(
            f"{NOTION_API_BASE}/file_uploads",
            headers=_notion_headers(api_key, json_body=True),
            json={"filename": src.name, "content_type": mime},
        )
        if init_resp.status_code != 200:
            return None
        upload_id = init_resp.json().get("id")
        if not upload_id:
            return None
        with src.open("rb") as fh:
            send_resp = client.post(
                f"{NOTION_API_BASE}/file_uploads/{upload_id}/send",
                headers=_notion_headers(api_key, json_body=False),
                files={"file": (src.name, fh, mime)},
            )
        if send_resp.status_code == 200:
            return str(upload_id)
    except Exception:
        return None
    return None


def _markdown_to_notion_blocks(
    md: str,
    *,
    uploaded_ids: Dict[str, str],
    by_placeholder: Dict[str, AssetItem],
) -> List[Dict[str, Any]]:
    """Convert cleaned Markdown into valid Notion block objects."""
    blocks: List[Dict[str, Any]] = []
    lines = md.replace("\r\n", "\n").splitlines()
    i = 0
    img_only_re = re.compile(r"^!\[([^\]]*)\]\((asset://[^\s)]+|https?://[^\s)]+)\)\s*$")

    while i < len(lines):
        raw = lines[i]
        stripped = raw.strip()
        if not stripped:
            i += 1
            continue

        # Code fence
        if stripped.startswith("```"):
            lang_hint = stripped[3:].strip().lower() or "plain text"
            notion_lang = lang_hint if lang_hint in {
                "python", "javascript", "typescript", "json", "bash", "shell", "html", "css",
                "sql", "go", "rust", "java", "c", "c++", "yaml", "markdown", "plain text",
            } else "plain text"
            code_lines: List[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            i += 1
            code_text = "\n".join(code_lines) or " "
            blocks.append(
                {
                    "object": "block",
                    "type": "code",
                    "code": {
                        "language": notion_lang,
                        "rich_text": [
                            {"type": "text", "text": {"content": code_text[k : k + MAX_RICH_TEXT_LEN]}}
                            for k in range(0, len(code_text), MAX_RICH_TEXT_LEN)
                        ],
                    },
                }
            )
            continue

        # Horizontal rule
        if re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", stripped):
            blocks.append({"object": "block", "type": "divider", "divider": {}})
            i += 1
            continue

        # Standalone image
        m_img = img_only_re.match(stripped)
        if m_img:
            alt, ref = m_img.group(1).strip(), m_img.group(2).strip()
            caption = _parse_inline_rich_text(alt) if alt else []
            if ref in uploaded_ids:
                blocks.append(
                    {
                        "object": "block",
                        "type": "image",
                        "image": {
                            "type": "file_upload",
                            "file_upload": {"id": uploaded_ids[ref]},
                            "caption": caption,
                        },
                    }
                )
            else:
                ext_url = by_placeholder[ref].original_url if ref in by_placeholder else ref
                if ext_url.startswith(("http://", "https://")):
                    blocks.append(
                        {
                            "object": "block",
                            "type": "image",
                            "image": {
                                "type": "external",
                                "external": {"url": ext_url},
                                "caption": caption,
                            },
                        }
                    )
            i += 1
            continue

        # Headings
        m_h = re.match(r"^(#{1,3})\s+(.+)$", stripped)
        if m_h:
            lvl = len(m_h.group(1))
            htype = f"heading_{lvl}"
            blocks.append(
                {
                    "object": "block",
                    "type": htype,
                    htype: {"rich_text": _parse_inline_rich_text(m_h.group(2).strip())[:95]},
                }
            )
            i += 1
            continue

        # Blockquote
        if stripped.startswith(">"):
            q_lines = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                q_lines.append(re.sub(r"^>\s?", "", lines[i].strip()))
                i += 1
            blocks.append(
                {
                    "object": "block",
                    "type": "quote",
                    "quote": {"rich_text": _parse_inline_rich_text("\n".join(q_lines))[:95]},
                }
            )
            continue

        # Bulleted list
        m_ul = re.match(r"^[-*+]\s+(.+)$", stripped)
        if m_ul:
            blocks.append(
                {
                    "object": "block",
                    "type": "bulleted_list_item",
                    "bulleted_list_item": {"rich_text": _parse_inline_rich_text(m_ul.group(1).strip())[:95]},
                }
            )
            i += 1
            continue

        # Numbered list
        m_ol = re.match(r"^\d+\.\s+(.+)$", stripped)
        if m_ol:
            blocks.append(
                {
                    "object": "block",
                    "type": "numbered_list_item",
                    "numbered_list_item": {"rich_text": _parse_inline_rich_text(m_ol.group(1).strip())[:95]},
                }
            )
            i += 1
            continue

        # Paragraph
        para_lines = [stripped]
        i += 1
        while i < len(lines):
            nxt = lines[i].strip()
            if (
                not nxt
                or nxt.startswith(("```", "#", ">", "- ", "* ", "+ "))
                or re.match(r"^\d+\.\s+", nxt)
                or re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", nxt)
                or img_only_re.match(nxt)
            ):
                break
            para_lines.append(nxt)
            i += 1
        para_txt = "\n".join(para_lines)
        for chunk_start in range(0, len(para_txt), MAX_RICH_TEXT_LEN * 4):
            sub_txt = para_txt[chunk_start : chunk_start + MAX_RICH_TEXT_LEN * 4]
            blocks.append(
                {
                    "object": "block",
                    "type": "paragraph",
                    "paragraph": {"rich_text": _parse_inline_rich_text(sub_txt)[:95]},
                }
            )

    return blocks


def _resolve_parent_and_properties(
    client: httpx.Client,
    api_key: str,
    parent_id: str,
    *,
    title: str,
    source_url: str,
    tags: List[str],
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Inspect whether `parent_id` is a Notion Database or Page, and build matching `parent` + `properties`."""
    db_resp = client.get(f"{NOTION_API_BASE}/databases/{parent_id}", headers=_notion_headers(api_key))
    if db_resp.status_code == 200:
        db_info = db_resp.json()
        db_props = db_info.get("properties") if isinstance(db_info.get("properties"), dict) else {}
        title_prop_name = "Name"
        props_payload: Dict[str, Any] = {}
        for pname, pspec in db_props.items():
            if not isinstance(pspec, dict):
                continue
            ptype = pspec.get("type")
            plower = pname.lower()
            if ptype == "title":
                title_prop_name = pname
            elif ptype == "url" and plower in ("url", "source", "link", "链接", "来源", "原文链接") and source_url.startswith("http"):
                props_payload[pname] = {"url": source_url}
            elif ptype == "multi_select" and plower in ("tags", "tag", "标签", "分类") and tags:
                props_payload[pname] = {"multi_select": [{"name": t[:80].replace(",", " ")} for t in tags[:10]]}
        props_payload[title_prop_name] = {"title": [{"type": "text", "text": {"content": title[:200]}}]}
        return {"database_id": parent_id}, props_payload

    return (
        {"page_id": parent_id},
        {"title": {"title": [{"type": "text", "text": {"content": title[:200]}}]}},
    )


def save_to_notion(
    result: ExtractorResult,
    markdown_body: str,
    *,
    title: str,
    cfg: ClipperConfig,
    notion_parent_id: Optional[str] = None,
    tags: Optional[List[str]] = None,
) -> Tuple[str, str]:
    """
    Create a Notion Page (under a Page or Database) with native local image uploads and full block batching.
    Returns `(page_id, page_url)`.
    """
    api_key = _require_notion_key(cfg)
    parent_id = extract_notion_id(notion_parent_id or cfg.notion_default_parent_id)
    clean_title = (title or result.title or "未命名剪藏笔记").strip()

    with httpx.Client(timeout=45.0) as client:
        if not parent_id:
            # Auto-discover first shared database or page if user didn't specify a default parent
            search_res = list_notion_destinations(cfg)
            items = search_res.get("items") or []
            if not items:
                raise ClipperError(
                    "notion_parent_missing",
                    "未找到已授权给 Notion Integration 的目标页面或数据库。",
                    platform="notion",
                    next_actions=[
                        "在 Notion 中打开你想存放剪藏的页面或数据库，点击右上角『... -> Connections』添加你的 Integration",
                        '或指定父节点：omni-clipper config set --notion-parent-id "<Notion页面或数据库链接>"',
                    ],
                )
            parent_id = str(items[0]["id"])

        by_placeholder: Dict[str, AssetItem] = {a.placeholder: a for a in result.assets}
        uploaded_ids: Dict[str, str] = {}
        for ph, asset in by_placeholder.items():
            if ph in markdown_body:
                uid = _upload_local_image_to_notion(client, api_key, asset)
                if uid:
                    uploaded_ids[ph] = uid

        # Strip redundant top `# Title` line since Notion Page title is already rendered prominently
        lines = markdown_body.lstrip().splitlines()
        if lines and re.match(r"^#{1,2}\s+(.+?)\s*$", lines[0]):
            first_h = re.sub(r"^#{1,2}\s+", "", lines[0]).strip()
            if first_h == clean_title:
                markdown_body = "\n".join(lines[1:]).lstrip()

        plat_label = PLATFORM_DISPLAY_NAMES.get(result.platform, result.platform)
        src_url = result.canonical_url or result.source_url
        clipped_date = time.strftime("%Y-%m-%d %H:%M", time.localtime())
        meta_txt = f"平台：{plat_label}"
        if result.author:
            meta_txt += f" ｜ 作者：{result.author}"
        if result.published_at:
            meta_txt += f" ｜ 发布：{result.published_at}"
        meta_txt += f" ｜ 剪藏：{clipped_date}"
        callout_spans = _parse_inline_rich_text(
            (f"[查看原链接]({src_url}) ｜ " if src_url.startswith("http") else f"来源：{src_url} ｜ ") + meta_txt
        )
        callout_block: Dict[str, Any] = {
            "object": "block",
            "type": "callout",
            "callout": {
                "rich_text": callout_spans,
                "icon": {"type": "emoji", "emoji": "📌"},
            },
        }

        all_blocks = [
            callout_block,
            *_markdown_to_notion_blocks(markdown_body, uploaded_ids=uploaded_ids, by_placeholder=by_placeholder),
        ]

        merged_tags = list(dict.fromkeys([*(result.tags or []), *(tags or [])]))
        parent_obj, props_obj = _resolve_parent_and_properties(
            client,
            api_key,
            parent_id,
            title=clean_title,
            source_url=src_url,
            tags=merged_tags,
        )

        create_resp = client.post(
            f"{NOTION_API_BASE}/pages",
            headers=_notion_headers(api_key),
            json={
                "parent": parent_obj,
                "properties": props_obj,
                "children": all_blocks[:100],
            },
        )
        if create_resp.status_code != 200:
            raise ClipperError(
                "notion_create_failed",
                f"创建 Notion 页面失败 (HTTP {create_resp.status_code}): {create_resp.text[:280]}",
                platform="notion",
            )
        created = create_resp.json()
        page_id = str(created.get("id") or "")
        page_url = str(created.get("url") or "")

        # Append remaining blocks in chunks of 100
        for offset in range(100, len(all_blocks), 100):
            batch = all_blocks[offset : offset + 100]
            patch_resp = client.patch(
                f"{NOTION_API_BASE}/blocks/{page_id}/children",
                headers=_notion_headers(api_key),
                json={"children": batch},
            )
            if patch_resp.status_code != 200:
                raise ClipperError(
                    "notion_append_failed",
                    f"追加 Notion 长文分块失败 (HTTP {patch_resp.status_code}): {patch_resp.text[:240]}",
                    platform="notion",
                )

    return page_id, page_url
