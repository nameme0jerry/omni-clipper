"""Obsidian local vault sink: YAML frontmatter, _assets localization, and readback verification."""

from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

from ..config import ClipperConfig
from ..models import AssetItem, ClipperError, ExtractorResult
from ..staging import sanitize_filename


IGNORED_DIR_NAMES = {".obsidian", ".trash", ".git", ".DS_Store", "_assets", "assets", "attachments"}


def _resolve_and_validate_subdir(vault_root: Path, subfolder: Optional[str]) -> Path:
    root_resolved = vault_root.expanduser().resolve()
    if not subfolder or not subfolder.strip():
        return root_resolved
    clean_sub = subfolder.strip().strip("/\\")
    candidate = (root_resolved / clean_sub).resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError as exc:
        raise ClipperError(
            "unsafe_obsidian_subfolder",
            f"非法的 Obsidian 子目录路径 {subfolder!r}（越出配置的知识库根目录）。",
        ) from exc
    return candidate


def list_obsidian_destinations(cfg: ClipperConfig, *, max_depth: int = 2) -> Dict[str, Any]:
    """Return existing subfolder tree inside the configured Obsidian root so Agents can route notes accurately."""
    root = cfg.resolved_obsidian_root()
    if root is None:
        return {
            "configured": False,
            "obsidian_root": "",
            "folders": [],
            "hint": "尚未配置 obsidian_root，可通过 omni-clipper init --obsidian-root <路径> 或 clipper_config 设置。",
        }
    root_exp = root.expanduser()
    if not root_exp.exists():
        return {
            "configured": True,
            "exists": False,
            "obsidian_root": str(root_exp),
            "folders": [],
            "hint": "配置的 obsidian_root 目录尚不存在，首次保存时将自动创建。",
        }

    max_d = max(1, min(int(max_depth), 4))
    folders: List[str] = ["."]

    def _walk(cur: Path, depth: int) -> None:
        if depth > max_d:
            return
        try:
            children = sorted(cur.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return
        for child in children:
            if not child.is_dir():
                continue
            if child.name.startswith(".") or child.name in IGNORED_DIR_NAMES or child.name == cfg.assets_dirname:
                continue
            rel = child.relative_to(root_exp).as_posix()
            folders.append(rel)
            _walk(child, depth + 1)

    _walk(root_exp, 1)
    return {
        "configured": True,
        "exists": True,
        "obsidian_root": str(root_exp),
        "folders": folders,
    }


def _build_frontmatter(
    result: ExtractorResult,
    *,
    title: str,
    tags: Optional[List[str]] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> str:
    merged_tags: List[str] = []
    for t in [*(result.tags or []), *(tags or [])]:
        clean_t = str(t).strip().lstrip("#").strip()
        if clean_t and clean_t not in merged_tags:
            merged_tags.append(clean_t)

    meta: Dict[str, Any] = {
        "title": title,
        "source": result.canonical_url or result.source_url,
        "platform": result.platform,
        "type": result.content_kind,
        "content_kind": result.content_kind,
    }
    if result.author:
        meta["author"] = result.author
    if result.published_at:
        meta["published"] = result.published_at
    meta["clipped_at"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    if merged_tags:
        meta["tags"] = merged_tags
    if extra and isinstance(extra, dict):
        for k, v in extra.items():
            if k and v is not None and k not in ("title", "source"):
                meta[str(k)] = v

    dumped = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False, default_flow_style=False).strip()
    return f"---\n{dumped}\n---\n\n"


def save_to_obsidian(
    result: ExtractorResult,
    markdown_body: str,
    *,
    title: str,
    cfg: ClipperConfig,
    obsidian_subfolder: Optional[str] = None,
    tags: Optional[List[str]] = None,
    frontmatter: Optional[Dict[str, Any]] = None,
    overwrite: bool = False,
) -> Tuple[str, int]:
    """
    Write verified Markdown + localized `_assets/` into the Obsidian vault.
    Returns `(saved_markdown_path, saved_assets_count)`.
    """
    vault_root = cfg.resolved_obsidian_root()
    if vault_root is None:
        raise ClipperError(
            "obsidian_not_configured",
            "尚未配置本地 Obsidian 目录路径（obsidian_root）。",
            next_actions=[
                '调用 clipper_config(action="set", obsidian_root="/path/to/your/Obsidian/Folder")',
                '或在终端执行：omni-clipper init --obsidian-root "/path/to/your/Obsidian/Folder"',
            ],
        )

    note_dir = _resolve_and_validate_subdir(vault_root, obsidian_subfolder)
    note_dir.mkdir(parents=True, exist_ok=True)

    safe_title = sanitize_filename(title or result.title, max_len=60)
    asset_prefix = re.sub(r"\s+", "_", safe_title)[:40].strip("_") or "clip"
    date_tag = time.strftime("%Y%m%d", time.localtime())

    # Copy referenced assets into <note_dir>/<assets_dirname>/ and rewrite placeholders
    by_placeholder: Dict[str, AssetItem] = {a.placeholder: a for a in result.assets}
    referenced = [p for p in by_placeholder if p in markdown_body]
    copied_count = 0
    rewritten_body = markdown_body

    if referenced:
        assets_dir = note_dir / cfg.assets_dirname
        assets_dir.mkdir(parents=True, exist_ok=True)
        for idx, ph in enumerate(referenced, start=1):
            asset = by_placeholder[ph]
            src_path = Path(asset.local_path)
            if not src_path.is_file():
                continue
            ext = src_path.suffix.lower() or ".jpg"
            dest_name = f"{asset_prefix}_{date_tag}_{idx:02d}{ext}"
            dest_path = assets_dir / dest_name
            shutil.copy2(src_path, dest_path)
            rel_link = f"{cfg.assets_dirname}/{dest_name}"
            rewritten_body = rewritten_body.replace(ph, rel_link)
            copied_count += 1

    # Strip existing leading YAML frontmatter in markdown_body if Agent accidentally wrote one
    stripped_body = re.sub(r"\A---\r?\n.*?\r?\n---\r?\n+", "", rewritten_body, count=1, flags=re.DOTALL).lstrip()
    fm = _build_frontmatter(result, title=title or result.title, tags=tags, extra=frontmatter)
    full_doc = fm + stripped_body.rstrip() + "\n"

    base_stem = f"{safe_title}_{date_tag}"
    note_path = note_dir / f"{base_stem}.md"
    if not overwrite and note_path.exists():
        suffix = 2
        while (note_dir / f"{base_stem}_{suffix}.md").exists():
            suffix += 1
        note_path = note_dir / f"{base_stem}_{suffix}.md"

    note_path.write_text(full_doc, encoding="utf-8")

    # Mandatory readback verification
    readback = note_path.read_text(encoding="utf-8")
    if readback != full_doc or len(readback.encode("utf-8")) == 0:
        raise ClipperError("obsidian_write_verify_failed", f"Obsidian 笔记写入回读校验失败：{note_path}")

    return str(note_path), copied_count
