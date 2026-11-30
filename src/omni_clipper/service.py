"""High-level application service shared identically by the Stdio MCP Server and CLI."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import (
    VALID_TARGETS,
    VALID_VIDEO_MODES,
    ClipperConfig,
    config_path,
    get_clipper_home,
    load_config,
    save_config,
)
from .ledger import ClipLedger
from .models import ClipperError, SaveResult
from .router import extract_source
from .sinks import list_feishu_destinations, list_obsidian_destinations, save_to_feishu, save_to_obsidian
from .staging import cleanup_job_media, load_job_manifest
from .verifier import verify_and_finalize_media_markdown, verify_article_markdown


def _format_mmss(sec: float) -> str:
    total = max(0, int(sec))
    hh, rem = divmod(total, 3600)
    mm, ss = divmod(rem, 60)
    return f"{hh:02d}:{mm:02d}:{ss:02d}" if hh else f"{mm:02d}:{ss:02d}"


def run_extract(
    source: str,
    *,
    whisper_model: Optional[str] = None,
    whisper_backend: Optional[str] = None,
    subs_only: bool = False,
    title_hint: Optional[str] = None,
    home: Optional[Path] = None,
) -> Dict[str, Any]:
    """Execute deterministic extraction + dedup lookup and return an Agent-ready payload."""
    base_home = home or get_clipper_home()
    cfg = load_config(base_home)
    ledger = ClipLedger(base_home / "ledger.sqlite3")

    res = extract_source(
        source,
        whisper_model=whisper_model,
        whisper_backend=whisper_backend,
        subs_only=subs_only,
        title_hint=title_hint,
        home=base_home,
    )

    existing = ledger.find_existing(source, res.canonical_url)

    # Number segments 1..N explicitly so Agents can construct 1-based `revisions` effortlessly
    transcript_view: Optional[Dict[str, Any]] = None
    if res.transcript is not None:
        indexed_segments = [
            {
                "index": idx,
                "timestamp": _format_mmss(seg.start),
                "start": round(seg.start, 2),
                "end": round(seg.end, 2),
                "text": seg.text,
            }
            for idx, seg in enumerate(res.transcript.segments, start=1)
        ]
        transcript_view = {
            "language": res.transcript.language,
            "duration_sec": round(res.transcript.duration_sec, 2),
            "duration_formatted": _format_mmss(res.transcript.duration_sec),
            "source_kind": res.transcript.source_kind,
            "model_size": res.transcript.model_size,
            "segment_count": len(indexed_segments),
            "segments": indexed_segments,
        }

    is_media = res.content_kind in ("video", "podcast")
    if is_media:
        guide = {
            "recommended_content_mode": cfg.default_video_mode,
            "switchable_modes": ["summary_and_transcript", "summary_only"],
            "required_sections": ["摘要", "亮点汇总（须含 [MM:SS] 时间戳）", "关键词", "分段视频总结"],
            "token_saver_tip": (
                "若为中文音视频且无需全文改写翻译，只需在 markdown_body 中写到『分段视频总结』为止，"
                "并在 clipper_save 中传 append_source_transcript=true（可选用 revisions 修正个别同音错字），"
                "引擎会自动校验并将 100% 完整逐字稿拼接到文末。"
            ),
        }
    else:
        guide = {
            "recommended_content_mode": "article",
            "required_structure": [
                "前置核心摘要（一句话概括全文 + 2~4 条粗体主题编号要点）",
                "分隔线 `---`",
                "纯净原文正文（严禁缩写改写原意；语义去除文末关注点赞广告杂讯；必须 100% 保留所有 `![...](asset://img_XX.ext)` 插图占位符）",
            ],
            "ocr_note": (
                "assets 中已包含离线 OCR 识别出的卡片文字 `ocr_text`，请合入对应图片下方。"
                if res.ocr_status == "completed_local"
                else (
                    "当前环境未启用本地原生 OCR，请直接用多模态读图能力读取 assets[].local_path 提取卡片文字。"
                    if res.ocr_status == "delegate_to_host_vision"
                    else "无额外卡片 OCR 需求。"
                )
            ),
        }

    return {
        "ok": True,
        "job_id": res.job_id,
        "platform": res.platform,
        "content_kind": res.content_kind,
        "source_url": res.source_url,
        "canonical_url": res.canonical_url,
        "title": res.title,
        "author": res.author,
        "published_at": res.published_at,
        "raw_markdown": res.raw_markdown,
        "shownotes_markdown": res.shownotes_markdown,
        "assets": [a.to_dict() for a in res.assets],
        "transcript": transcript_view,
        "ocr_status": res.ocr_status,
        "warnings": res.warnings,
        "existing_clips": existing,
        "duplicate_detected": bool(existing),
        "default_target": cfg.default_target,
        "formatting_guide": guide,
    }


def run_destinations(
    *,
    target: str = "all",
    feishu_space_id: Optional[str] = None,
    feishu_parent_token: Optional[str] = None,
    obsidian_max_depth: int = 2,
    check_url: Optional[str] = None,
    home: Optional[Path] = None,
) -> Dict[str, Any]:
    """Query available Obsidian folders, Feishu Wiki spaces/nodes, and optional URL history."""
    base_home = home or get_clipper_home()
    cfg = load_config(base_home)
    tgt = (target or "all").strip().lower()
    out: Dict[str, Any] = {
        "ok": True,
        "default_target": cfg.default_target,
    }

    if tgt in ("all", "both", "obsidian"):
        out["obsidian"] = list_obsidian_destinations(cfg, max_depth=obsidian_max_depth)

    if tgt in ("all", "both", "feishu"):
        try:
            out["feishu"] = list_feishu_destinations(space_id=feishu_space_id, parent_token=feishu_parent_token)
        except ClipperError as exc:
            if tgt == "feishu":
                raise
            out["feishu"] = {"available": False, "error": exc.message, "error_code": exc.code, "next_actions": exc.next_actions}

    if check_url and check_url.strip():
        ledger = ClipLedger(base_home / "ledger.sqlite3")
        out["existing_clips"] = ledger.find_existing(check_url.strip())

    return out


def run_save(
    *,
    job_id: str,
    title: str,
    markdown_body: str,
    target: Optional[str] = None,
    content_mode: Optional[str] = None,
    append_source_transcript: bool = False,
    revisions: Optional[List[Dict[str, Any]]] = None,
    obsidian_subfolder: Optional[str] = None,
    tags: Optional[List[str]] = None,
    frontmatter: Optional[Dict[str, Any]] = None,
    feishu_space_id: Optional[str] = None,
    feishu_parent_token: Optional[str] = None,
    allow_missing_assets: bool = False,
    allow_duplicate: bool = True,
    overwrite: bool = False,
    home: Optional[Path] = None,
) -> Dict[str, Any]:
    """Verify Markdown against staging manifest, write to Obsidian and/or Feishu, and record in SQLite ledger."""
    base_home = home or get_clipper_home()
    cfg = load_config(base_home)
    result = load_job_manifest(job_id, base_home)

    resolved_target = (target or cfg.default_target or "obsidian").strip().lower()
    if resolved_target not in VALID_TARGETS:
        raise ClipperError(
            "invalid_target",
            f"不支持的归档目标 target={resolved_target!r}，可选：obsidian / feishu / both。",
        )

    ledger = ClipLedger(base_home / "ledger.sqlite3")
    existing = ledger.find_existing(result.source_url, result.canonical_url)
    if existing and not allow_duplicate:
        raise ClipperError(
            "duplicate_clip",
            f"该内容已在历史账本中剪藏过（共 {len(existing)} 条记录）；如确认重复归档请传 allow_duplicate=true。",
            details={"existing_clips": existing},
        )

    clean_title = (title or result.title or "未命名笔记").strip()
    is_media = result.content_kind in ("video", "podcast")

    if is_media:
        mode = (content_mode or cfg.default_video_mode or "summary_and_transcript").strip()
        if mode == "auto":
            mode = cfg.default_video_mode
        if mode == "article":
            raise ClipperError(
                "invalid_content_mode",
                "当前内容为音视频/播客，content_mode 请传 summary_and_transcript（默认含逐字稿）或 summary_only（仅总结）。",
            )
        verified_md, verification = verify_and_finalize_media_markdown(
            result,
            markdown_body,
            title=clean_title,
            content_mode=mode,
            append_source_transcript=bool(append_source_transcript),
            revisions=revisions,
        )
    else:
        verified_md, verification = verify_article_markdown(
            result,
            markdown_body,
            title=clean_title,
            allow_missing_assets=bool(allow_missing_assets),
        )

    save_outcome = SaveResult(
        ok=True,
        job_id=job_id,
        target=resolved_target,
        verification=verification,
        warnings=list(result.warnings),
    )
    if existing:
        save_outcome.warnings.append(f"提示：该链接此前已有 {len(existing)} 条历史剪藏记录。")

    if resolved_target in ("obsidian", "both"):
        obs_path, obs_assets = save_to_obsidian(
            result,
            verified_md,
            title=clean_title,
            cfg=cfg,
            obsidian_subfolder=obsidian_subfolder,
            tags=tags,
            frontmatter=frontmatter,
            overwrite=overwrite,
        )
        save_outcome.obsidian_path = obs_path
        save_outcome.obsidian_assets_saved = obs_assets

    if resolved_target in ("feishu", "both"):
        node_tok, doc_id, doc_url = save_to_feishu(
            result,
            verified_md,
            title=clean_title,
            cfg=cfg,
            feishu_space_id=feishu_space_id,
            feishu_parent_token=feishu_parent_token,
        )
        save_outcome.feishu_node_token = node_tok
        save_outcome.feishu_doc_id = doc_id
        save_outcome.feishu_url = doc_url

    ledger.record(
        original_source=result.source_url,
        canonical_url=result.canonical_url,
        platform=result.platform,
        content_kind=result.content_kind,
        title=clean_title,
        target=resolved_target,
        obsidian_path=save_outcome.obsidian_path,
        feishu_url=save_outcome.feishu_url,
        feishu_node_token=save_outcome.feishu_node_token,
    )

    if result.staging_dir:
        cleanup_job_media(Path(result.staging_dir))

    return save_outcome.to_dict()


def run_config(
    *,
    action: str = "get",
    obsidian_root: Optional[str] = None,
    assets_dirname: Optional[str] = None,
    default_target: Optional[str] = None,
    default_video_mode: Optional[str] = None,
    default_whisper_model: Optional[str] = None,
    default_whisper_backend: Optional[str] = None,
    feishu_default_space_id: Optional[str] = None,
    feishu_default_parent_token: Optional[str] = None,
    home: Optional[Path] = None,
) -> Dict[str, Any]:
    """Read or update ~/.omni-clipper/config.json."""
    base_home = home or get_clipper_home()
    cfg = load_config(base_home)
    act = (action or "get").strip().lower()

    if act == "get":
        return {
            "ok": True,
            "config_file": str(config_path(base_home)),
            "config": cfg.to_dict(),
        }

    if act != "set":
        raise ClipperError("invalid_config_action", f"action 仅支持 get 或 set，收到：{action!r}")

    updates = {
        "obsidian_root": obsidian_root,
        "assets_dirname": assets_dirname,
        "default_target": default_target,
        "default_video_mode": default_video_mode,
        "default_whisper_model": default_whisper_model,
        "default_whisper_backend": default_whisper_backend,
        "feishu_default_space_id": feishu_default_space_id,
        "feishu_default_parent_token": feishu_default_parent_token,
    }
    changed = []
    for k, v in updates.items():
        if v is not None:
            setattr(cfg, k, str(v).strip())
            changed.append(k)

    try:
        saved_path = save_config(cfg, base_home)
    except ValueError as exc:
        raise ClipperError("invalid_config_value", str(exc)) from exc

    return {
        "ok": True,
        "updated_fields": changed,
        "config_file": str(saved_path),
        "config": cfg.to_dict(),
    }
