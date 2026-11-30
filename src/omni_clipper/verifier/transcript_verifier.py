"""Deterministic verifier and source-transcript assembler for video & podcast notes."""

from __future__ import annotations

import bisect
import re
import unicodedata
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from ..models import ClipperError, ExtractorResult, TranscriptSegment


SUMMARY_SECTION_ALIASES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("摘要", ("摘要", "核心摘要", "内容摘要")),
    ("亮点汇总", ("亮点汇总", "核心亮点", "要点汇总")),
    ("关键词", ("关键词", "核心关键词", "标签")),
    ("分段视频总结", ("分段视频总结", "分段总结", "分段播客总结", "章节总结")),
)
TRANSCRIPT_HEADER_ALIASES: Tuple[str, ...] = (
    "全文逐字稿（必须完整输出）",
    "全文逐字稿(必须完整输出)",
    "全文逐字稿",
    "完整逐字稿",
    "逐字稿",
)

CJK_END_PUNCT = set("，。！？；：、,.!?;:…—”’）)】》")


def normalize_for_verification(text: str) -> str:
    """
    NFKC + casefold normalization that ignores whitespace and ordinary punctuation,
    while strictly preserving alphanumeric tokens, CJK characters, percentages,
    signed quantities, and decimal points between digits.
    """
    norm = unicodedata.normalize("NFKC", text or "").casefold()
    norm = re.sub(r"(?<=\d)\s*[-–—−]\s*(?=\d)", "−", norm)
    norm = re.sub(r"(?<![A-Za-z0-9])[-–−](?=\s*\d)", "−", norm)
    norm = re.sub(r"(?<=\d)\.(?=\d)", "．", norm)
    return "".join(ch for ch in norm if ch.isalnum() or ch in "%‰‱+−．")


def _match_section_line(line: str, aliases: Sequence[str]) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    # Match `**摘要**`, `### 摘要`, `## **摘要**`, `**摘要：**`
    cleaned = re.sub(r"^#{1,4}\s*", "", stripped)
    cleaned = re.sub(r"^\*\*(.+?)\*\*[:：]?$", r"\1", cleaned)
    cleaned = cleaned.rstrip(":：").strip()
    return cleaned in aliases


def _ensure_top_heading(lines: List[str], fallback_title: str) -> List[str]:
    non_empty_idx = next((i for i, ln in enumerate(lines) if ln.strip()), None)
    if non_empty_idx is None:
        return [f"## {fallback_title}"]
    first = lines[non_empty_idx].strip()
    # If first line is already a heading (`# ...` / `## ...`) and not one of the section headers, keep it.
    all_sec_aliases = [a for _, group in SUMMARY_SECTION_ALIASES for a in group] + list(TRANSCRIPT_HEADER_ALIASES)
    if re.match(r"^#{1,3}\s+\S+", first) and not _match_section_line(first, all_sec_aliases):
        return lines[non_empty_idx:]
    return [f"## {fallback_title}", ""] + lines[non_empty_idx:]


def _locate_sections(
    lines: List[str],
    *,
    require_transcript_section: bool,
) -> Tuple[Dict[str, Tuple[int, int]], Optional[Tuple[int, int]]]:
    """Validate section presence, uniqueness, ordering, and non-empty bodies."""
    positions: List[Tuple[str, int]] = []
    for canonical, aliases in SUMMARY_SECTION_ALIASES:
        hits = [i for i, ln in enumerate(lines) if _match_section_line(ln, aliases)]
        if not hits:
            raise ClipperError(
                "summary_structure_invalid",
                f"缺少必填栏目“**{canonical}**”，请按规范包含：摘要、亮点汇总、关键词、分段视频总结。",
            )
        if len(hits) > 1:
            raise ClipperError(
                "summary_structure_invalid",
                f"栏目“**{canonical}**”重复出现了 {len(hits)} 次，须仅出现一次。",
            )
        positions.append((canonical, hits[0]))

    tr_hits = [i for i, ln in enumerate(lines) if _match_section_line(ln, TRANSCRIPT_HEADER_ALIASES)]
    if require_transcript_section:
        if not tr_hits:
            raise ClipperError(
                "transcript_section_missing",
                "当前为含逐字稿模式（summary_and_transcript），缺少“**全文逐字稿（必须完整输出）**”栏目；"
                "或可在调用 clipper_save 时设置 append_source_transcript=true 由本地引擎自动拼接完整源逐字稿。",
            )
        if len(tr_hits) > 1:
            raise ClipperError("summary_structure_invalid", "“全文逐字稿”栏目重复出现，须仅出现一次。")
        positions.append(("全文逐字稿", tr_hits[0]))
    elif tr_hits:
        # Even if not required, record its boundary so分段视频总结 body doesn't swallow it
        positions.append(("全文逐字稿", tr_hits[0]))

    indices = [idx for _, idx in positions]
    if indices != sorted(indices):
        raise ClipperError(
            "summary_structure_invalid",
            "总结栏目顺序不符，必须依次为：摘要 -> 亮点汇总 -> 关键词 -> 分段视频总结"
            + (" -> 全文逐字稿（必须完整输出）" if require_transcript_section else ""),
        )

    spans: Dict[str, Tuple[int, int]] = {}
    for pos_idx, (name, start_line) in enumerate(positions):
        end_line = positions[pos_idx + 1][1] if pos_idx + 1 < len(positions) else len(lines)
        body_lines = lines[start_line + 1 : end_line]
        if name != "全文逐字稿" or require_transcript_section:
            if not any(ln.strip() for ln in body_lines):
                raise ClipperError("summary_structure_invalid", f"栏目“**{name}**”内容为空。")
        spans[name] = (start_line + 1, end_line)

    # Check timestamp presence in 亮点汇总 (unless transcript has 0 duration)
    hl_start, hl_end = spans["亮点汇总"]
    hl_text = "\n".join(lines[hl_start:hl_end])
    if not re.search(r"\b\d{1,2}:\d{2}(?::\d{2})?\b", hl_text):
        raise ClipperError(
            "summary_highlights_missing_timestamps",
            "“**亮点汇总**”中需包含对应的 `[MM:SS]` 时间戳定位（例如 `- [01:14] 核心观点...`）。",
        )

    tr_span = spans.get("全文逐字稿")
    return spans, tr_span


def _is_chinese_language(lang: Optional[str]) -> bool:
    raw = (lang or "").lower().strip()
    if raw.startswith("ai-"):
        raw = raw[3:]
    primary = raw.split("-")[0].split("_")[0]
    if not primary:
        return True
    return primary in ("zh", "cmn", "yue", "zho", "chi", "wuu", "nan", "hak", "auto")


def iter_source_blocks(
    segments: Sequence[TranscriptSegment],
    language: Optional[str],
    revisions: Optional[List[Dict[str, Any]]] = None,
    *,
    enforce_foreign_translation: bool = False,
) -> Iterator[Tuple[int, int, float, str, str]]:
    """
    Yield `(start_idx_1based, end_idx_1based, start_sec, raw_text, normalized_text)` in strict segment order.
    Validates `revisions` ranges (1-based inclusive, ordered, non-overlapping, 1..20 segments each).
    """
    if not segments:
        raise ClipperError("empty_transcript", "提取结果中没有可用的逐字稿段落（segments 为空）。")

    rev_list = [] if revisions is None else revisions
    if not isinstance(rev_list, list):
        raise ClipperError("invalid_revisions", "revisions 参数必须为对象数组。")

    needs_translation = enforce_foreign_translation and not _is_chinese_language(language)
    by_start: Dict[int, Tuple[int, str]] = {}
    last = 0
    total = len(segments)

    for entry in rev_list:
        if not isinstance(entry, dict):
            raise ClipperError("invalid_revisions", "revisions 数组中的每一项必须是包含 start/end/text 的对象。")
        start = entry.get("start")
        end = entry.get("end")
        text = entry.get("text")
        if (
            type(start) is not int
            or type(end) is not int
            or not isinstance(text, str)
            or not (1 <= start <= end <= total)
            or start <= last
            or (end - start >= 20)
            or not normalize_for_verification(text)
        ):
            raise ClipperError(
                "invalid_revisions",
                f"revisions 范围无效（问题项：{entry!r}）：须按 1..{total} 段号严格递增、互不重叠，每项最多合并 20 段且包含非空正文。",
            )
        if needs_translation and start != last + 1:
            raise ClipperError(
                "missing_translation_segment",
                f"外语逐字稿翻译缺少源段第 {last + 1} 段，请在 revisions 中连续覆盖全段。",
            )
        by_start[start] = (end, text)
        last = end

    if needs_translation and last != total:
        raise ClipperError(
            "missing_translation_segment",
            f"外语逐字稿翻译缺少源段第 {last + 1}..{total} 段；"
            "若需直接附带原语言逐字稿，可设置 append_source_transcript=true 且不传未完成的部分翻译。",
        )

    idx = 1
    while idx <= total:
        if idx in by_start:
            end_idx, raw_txt = by_start[idx]
        else:
            end_idx, raw_txt = idx, segments[idx - 1].text
        yield idx, end_idx, segments[idx - 1].start, raw_txt, normalize_for_verification(raw_txt)
        idx = end_idx + 1


def assemble_readable_transcript(
    segments: Sequence[TranscriptSegment],
    language: Optional[str],
    revisions: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """
    Deterministically assemble 100% of source segments (plus any verified revisions) into readable paragraphs
    without injecting any alphanumeric characters that could alter verification hashes.
    """
    blocks = list(iter_source_blocks(segments, language, revisions, enforce_foreign_translation=False))
    is_cjk = _is_chinese_language(language) or any(
        "\u4e00" <= ch <= "\u9fff" for _, _, _, txt, _ in blocks[:10] for ch in txt
    )

    paragraphs: List[str] = []
    cur_parts: List[str] = []
    cur_chars = 0
    prev_end_sec: Optional[float] = None

    for start_idx, end_idx, start_sec, raw_txt, _ in blocks:
        piece = (raw_txt or "").strip()
        if not piece:
            continue
        end_sec = segments[end_idx - 1].end
        pause = (start_sec - prev_end_sec) if prev_end_sec is not None else 0.0

        # Paragraph break on natural speech pause or comfortable reading length
        should_break = False
        if cur_parts:
            if pause >= 1.8 and cur_chars >= 60:
                should_break = True
            elif cur_chars >= 220:
                should_break = True

        if should_break:
            paragraphs.append(_join_paragraph_parts(cur_parts, is_cjk=is_cjk))
            cur_parts = []
            cur_chars = 0

        cur_parts.append(piece)
        cur_chars += len(piece)
        prev_end_sec = end_sec

    if cur_parts:
        paragraphs.append(_join_paragraph_parts(cur_parts, is_cjk=is_cjk))

    return "\n\n".join(p for p in paragraphs if p.strip())


def _join_paragraph_parts(parts: List[str], *, is_cjk: bool) -> str:
    if not parts:
        return ""
    if not is_cjk:
        joined = " ".join(p.strip() for p in parts if p.strip())
        return re.sub(r"\s+", " ", joined).strip()

    buf: List[str] = []
    for idx, p in enumerate(parts):
        clean = p.strip()
        if not clean:
            continue
        is_last = idx == len(parts) - 1
        if clean[-1] in CJK_END_PUNCT:
            # If last segment in paragraph ends with comma, upgrade to period
            if is_last and clean[-1] in ("，", ",", "、"):
                clean = clean[:-1] + "。"
            buf.append(clean)
        else:
            buf.append(clean + ("。" if is_last else "，"))
    return "".join(buf)


def verify_and_finalize_media_markdown(
    result: ExtractorResult,
    markdown_body: str,
    *,
    title: str,
    content_mode: str = "summary_and_transcript",
    append_source_transcript: bool = False,
    revisions: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[str, Dict[str, Any]]:
    """
    Verify summary sections and (when `content_mode == 'summary_and_transcript'`) guarantee
    100% verbatim transcript completeness against `result.transcript.segments`.
    Returns `(final_markdown_body, verification_report)`.
    """
    if content_mode not in ("summary_and_transcript", "summary_only"):
        raise ClipperError(
            "invalid_content_mode",
            f"不支持的 content_mode: {content_mode!r}，可选 summary_and_transcript 或 summary_only。",
        )

    raw_lines = (markdown_body or "").strip().splitlines()
    if not raw_lines:
        raise ClipperError("empty_markdown", "提交的 markdown_body 为空。")

    lines = _ensure_top_heading(raw_lines, title or result.title)

    if content_mode == "summary_only":
        spans, tr_span = _locate_sections(lines, require_transcript_section=False)
        # If Agent accidentally included transcript when user asked for summary_only, strip it cleanly
        if tr_span is not None:
            tr_header_idx = tr_span[0] - 1
            lines = lines[:tr_header_idx]
        final_md = "\n".join(lines).strip() + "\n"
        return final_md, {
            "mode": "summary_only",
            "verified": True,
            "sections_checked": [name for name, _ in SUMMARY_SECTION_ALIASES],
        }

    # Mode: summary_and_transcript
    if result.transcript is None or not result.transcript.segments:
        raise ClipperError(
            "missing_source_transcript",
            "该任务的提取结果不包含逐字稿段落，无法使用 summary_and_transcript 模式。",
        )

    segments = result.transcript.segments
    lang = result.transcript.language

    if append_source_transcript:
        spans, existing_tr_span = _locate_sections(lines, require_transcript_section=False)
        if existing_tr_span is not None:
            # Strip partial/duplicate transcript section before appending authoritative source transcript
            lines = lines[: existing_tr_span[0] - 1]
        assembled = assemble_readable_transcript(segments, lang, revisions)
        lines = [ln for ln in lines]
        while lines and not lines[-1].strip():
            lines.pop()
        lines.extend(["", "**全文逐字稿（必须完整输出）**", "", *assembled.splitlines()])

    # Now run strict character-level normalized verification on the full document
    _, tr_span = _locate_sections(lines, require_transcript_section=True)
    assert tr_span is not None
    actual_tr_text = "\n".join(lines[tr_span[0] : tr_span[1]])
    actual_norm = normalize_for_verification(actual_tr_text)

    blocks = list(
        iter_source_blocks(
            segments,
            lang,
            revisions,
            enforce_foreign_translation=not append_source_transcript,
        )
    )
    expected_norm = "".join(b[4] for b in blocks)

    if not expected_norm or not actual_norm:
        raise ClipperError("empty_transcript", "全文逐字稿正文为空，无法通过完整性校验。")

    if actual_norm != expected_norm:
        offset = next(
            (i for i, (a, b) in enumerate(zip(actual_norm, expected_norm)) if a != b),
            min(len(actual_norm), len(expected_norm)),
        )
        if offset == len(expected_norm) and len(actual_norm) > len(expected_norm):
            extra_tail = actual_norm[offset : offset + 30]
            raise ClipperError(
                "transcript_extra_trailing_text",
                f"逐字稿末尾多出未登记的额外内容（归一化片段：{extra_tail!r}）；请勿在逐字稿栏目内附加交付说明或结语。",
            )
        ends: List[int] = []
        for b in blocks:
            ends.append((ends[-1] if ends else 0) + len(b[4]))
        mismatch_idx = min(bisect.bisect_right(ends, offset), len(blocks) - 1)
        seg_start, seg_end, start_sec, src_raw, _ = blocks[mismatch_idx]
        seg_label = f"第 {seg_start} 段" if seg_start == seg_end else f"第 {seg_start}–{seg_end} 段"
        mm, ss = divmod(int(start_sec), 60)
        raise ClipperError(
            "transcript_verification_failed",
            f"逐字稿完整性校验未通过：首次与源字幕/转写不一致位于 {seg_label}（[{mm:02d}:{ss:02d}]，源文：{src_raw[:60]!r}）。"
            "请补齐漏段、恢复源顺序，或改传 append_source_transcript=true 由引擎自动拼接全量源段。",
            details={
                "segment_start": seg_start,
                "segment_end": seg_end,
                "timestamp_sec": round(start_sec, 2),
                "expected_excerpt": src_raw[:100],
            },
        )

    final_md = "\n".join(lines).strip() + "\n"
    return final_md, {
        "mode": "summary_and_transcript",
        "verified": True,
        "append_source_transcript": append_source_transcript,
        "source_segments": len(segments),
        "checked_blocks": len(blocks),
        "revised_blocks": len(revisions or []),
        "normalized_characters": len(expected_norm),
    }
