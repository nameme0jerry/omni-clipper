"""Feishu Wiki / Docs sink powered by official open-source `lark-cli`."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..config import ClipperConfig
from ..models import AssetItem, ClipperError, ExtractorResult


PLATFORM_DISPLAY_NAMES = {
    "wechat_mp": "微信公众号",
    "xiaohongshu": "小红书",
    "zhihu": "知乎",
    "weibo": "微博",
    "bilibili": "B站",
    "youtube": "YouTube",
    "douyin": "抖音",
    "wechat_channels": "微信视频号",
    "podcast": "播客",
    "web": "网页",
    "local_media": "本地音视频",
}


def find_lark_cli() -> Optional[str]:
    for cand in (shutil.which("lark-cli"), "/opt/homebrew/bin/lark-cli", "/usr/local/bin/lark-cli"):
        if cand and Path(cand).is_file():
            return cand
    return None


def _extract_json_from_output(stdout: str, stderr: str = "") -> Dict[str, Any]:
    """Parse JSON object emitted by `lark-cli --format json`, ignoring stray log lines."""
    for blob in (stdout, stderr):
        text = (blob or "").strip()
        if not text:
            continue
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
        # Find first `{` to last `}`
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(text[start : end + 1])
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                continue
    return {}


def _lark_env() -> Dict[str, str]:
    env = dict(os.environ)
    env["LARKSUITE_CLI_NO_UPDATE_NOTIFIER"] = "1"
    env["LARKSUITE_CLI_NO_SKILLS_NOTIFIER"] = "1"
    return env


def _run_lark_cli(args: List[str], *, cwd: Optional[str] = None, timeout: int = 120) -> Dict[str, Any]:
    lark_bin = find_lark_cli()
    if not lark_bin:
        raise ClipperError(
            "lark_cli_missing",
            "未检测到飞书官方命令行工具 `lark-cli`。",
            platform="feishu",
            next_actions=[
                "安装飞书官方 CLI：npm install -g @larksuite/cli（或 brew 安装）",
                "完成用户登录授权：lark-cli config init && lark-cli auth login --domain docs,drive --no-wait --json",
            ],
        )

    no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    proc = subprocess.run(
        [lark_bin, *args],
        cwd=cwd,
        env=_lark_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=no_win,
    )
    payload = _extract_json_from_output(proc.stdout, proc.stderr)
    combined_err = (proc.stderr or proc.stdout or "").strip()

    # Per lark-cli JSON contract: success has returncode == 0 and `ok: true` (no top-level `code` field!).
    err_obj = payload.get("error") if isinstance(payload.get("error"), dict) else {}
    top_code_bad = payload.get("code") not in (None, 0)
    if proc.returncode != 0 or payload.get("ok") is False or top_code_bad:
        err_msg = str(
            err_obj.get("message")
            or payload.get("msg")
            or payload.get("message")
            or (payload.get("error") if isinstance(payload.get("error"), str) else "")
            or combined_err
            or f"lark-cli exited with {proc.returncode}"
        )
        hint = str(err_obj.get("hint") or "").strip()
        missing_scopes = err_obj.get("missing_scopes") or []
        lower = f"{err_msg} {err_obj.get('type', '')} {err_obj.get('subtype', '')}".lower()
        if any(tok in lower for tok in ("login", "unauthorized", "token", "scope", "auth", "permission", "999916")):
            actions = []
            if hint:
                actions.append(hint)
            if missing_scopes and isinstance(missing_scopes, list):
                scopes_arg = " ".join(str(s) for s in missing_scopes)
                actions.append(f'lark-cli auth login --scope "{scopes_arg}" --no-wait --json')
            else:
                actions.append("在终端运行：lark-cli auth login --domain docs --domain drive --no-wait --json")
            actions.append("检查登录状态：lark-cli auth status --json")
            raise ClipperError(
                "feishu_auth_required",
                f"飞书知识库授权不足或登录已过期：{err_msg[:240]}",
                platform="feishu",
                next_actions=actions,
                details={"raw": payload or combined_err[:400]},
            )
        raise ClipperError(
            "feishu_cli_error",
            f"调用 lark-cli 失败：{err_msg[:300]}",
            platform="feishu",
            details={"args": args, "raw": payload or combined_err[:400]},
        )

    return payload


def check_feishu_status() -> Dict[str, Any]:
    lark_bin = find_lark_cli()
    if not lark_bin:
        return {"installed": False, "authenticated": False, "binary": None, "note": "未安装 lark-cli"}
    try:
        no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        proc = subprocess.run(
            [lark_bin, "auth", "status", "--json"],
            env=_lark_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=no_win,
        )
        data = _extract_json_from_output(proc.stdout, proc.stderr)
        inner = data.get("data") if isinstance(data.get("data"), dict) else data
        identities = inner.get("identities") if isinstance(inner.get("identities"), dict) else {}
        user_ident = identities.get("user") if isinstance(identities.get("user"), dict) else {}
        user_status = str(user_ident.get("status") or "").lower()
        token_status = str(user_ident.get("tokenStatus") or "").lower()

        if user_ident:
            authed = user_status in ("logged_in", "active", "ready", "ok", "valid") or token_status in ("valid", "active", "ok")
        else:
            combined = f"{proc.stdout}\n{proc.stderr}".lower()
            authed = proc.returncode == 0 and "not logged in" not in combined and data.get("ok") is not False

        return {
            "installed": True,
            "authenticated": authed,
            "binary": lark_bin,
            "user_name": user_ident.get("userName"),
            "details": data or (proc.stdout.strip()[:200]),
        }
    except Exception as exc:
        return {"installed": True, "authenticated": False, "binary": lark_bin, "note": str(exc)}


def list_feishu_destinations(
    *,
    space_id: Optional[str] = None,
    parent_token: Optional[str] = None,
) -> Dict[str, Any]:
    """List Feishu Wiki spaces or child nodes under a space/parent token."""
    if not space_id:
        res = _run_lark_cli(["wiki", "+space-list", "--as", "user", "--format", "json"], timeout=30)
        data = res.get("data") if isinstance(res.get("data"), dict) else res
        items = data.get("items") or data.get("spaces") or []
        return {
            "mode": "spaces",
            "personal_library_supported": True,
            "personal_library_hint": "不传 space_id 与 parent_token 时默认存入飞书『我的知识库 (my_library)』。",
            "spaces": items,
        }

    cmd = ["wiki", "+node-list", "--as", "user", "--space-id", space_id.strip(), "--format", "json"]
    if parent_token and parent_token.strip():
        cmd.extend(["--parent-node-token", parent_token.strip()])
    res = _run_lark_cli(cmd, timeout=30)
    data = res.get("data") if isinstance(res.get("data"), dict) else res
    items = data.get("items") or data.get("nodes") or []
    return {
        "mode": "nodes",
        "space_id": space_id.strip(),
        "parent_token": (parent_token or "").strip() or None,
        "nodes": items,
    }


def _sanitize_markdown_for_feishu(md: str) -> str:
    """
    Escape stray raw `<tag>` tokens outside fenced code blocks and inline code spans
    so Feishu's Markdown-to-Docx XML parser never chokes on `<div...>`, `<T>`, or `<Users>` in technical text,
    while preserving standard `<https://...>` autolinks and `@./_assets/...` image links.
    """
    out_lines: List[str] = []
    in_fence = False
    tag_re = re.compile(r"<(?!(?:https?://|mailto:|@\.\/))([A-Za-z!/][^>\n]{0,80})>")

    for line in md.splitlines():
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
            out_lines.append(line)
            continue
        if in_fence:
            out_lines.append(line)
            continue
        # Preserve inline code spans `...`
        parts = re.split(r"(`+[^`]*`+)", line)
        for i in range(0, len(parts), 2):
            parts[i] = tag_re.sub(r"&lt;\1&gt;", parts[i])
        out_lines.append("".join(parts))

    return "\n".join(out_lines)


def _strip_duplicate_top_title(md: str, title: str) -> str:
    lines = md.lstrip().splitlines()
    if not lines:
        return md
    m = re.match(r"^#{1,2}\s+(.+?)\s*$", lines[0])
    if m and m.group(1).strip() == title.strip():
        rest = "\n".join(lines[1:]).lstrip()
        return rest or md
    return md


def _extract_doc_identifiers(payload: Dict[str, Any]) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Extract `(node_token, doc_id, url)` across `docs +create` and `wiki +node-create` responses."""
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    node = data.get("node") if isinstance(data.get("node"), dict) else data

    node_token = (
        node.get("node_token")
        or data.get("node_token")
        or data.get("wiki_token")
    )
    doc_id = (
        data.get("doc_id")
        or data.get("document_id")
        or node.get("obj_token")
        or data.get("obj_token")
    )
    url = (
        data.get("doc_url")
        or data.get("url")
        or node.get("url")
        or node.get("node_url")
    )
    return (
        str(node_token) if node_token else None,
        str(doc_id) if doc_id else None,
        str(url) if url else None,
    )


def save_to_feishu(
    result: ExtractorResult,
    markdown_body: str,
    *,
    title: str,
    cfg: ClipperConfig,
    feishu_space_id: Optional[str] = None,
    feishu_parent_token: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """
    Create a Feishu Wiki node / Doc with localized images uploaded natively via `@./_assets/img_XX.ext`.
    Returns `(node_token, doc_id, url)`.
    """
    clean_title = (title or result.title or "未命名剪藏笔记").strip()[:120]
    space = (feishu_space_id if feishu_space_id is not None else cfg.feishu_default_space_id).strip()
    parent = (feishu_parent_token if feishu_parent_token is not None else cfg.feishu_default_parent_token).strip()

    plat_label = PLATFORM_DISPLAY_NAMES.get(result.platform, result.platform)
    src_url = result.canonical_url or result.source_url
    clipped_date = time.strftime("%Y-%m-%d %H:%M", time.localtime())
    meta_parts = [f"**来源**：[原链接]({src_url})" if src_url.startswith("http") else f"**来源**：`{src_url}`"]
    meta_parts.append(f"**平台**：{plat_label}")
    if result.author:
        meta_parts.append(f"**作者**：{result.author}")
    if result.published_at:
        meta_parts.append(f"**发布**：{result.published_at}")
    meta_parts.append(f"**剪藏**：{clipped_date}")
    header_callout = "> " + " ｜ ".join(meta_parts) + "\n\n"

    body = _strip_duplicate_top_title(markdown_body, clean_title)

    with tempfile.TemporaryDirectory(prefix="omni_feishu_") as tmp_dir:
        stage = Path(tmp_dir)
        assets_dir = stage / "_assets"
        by_placeholder: Dict[str, AssetItem] = {a.placeholder: a for a in result.assets}
        referenced = [p for p in by_placeholder if p in body]

        if referenced:
            assets_dir.mkdir(parents=True, exist_ok=True)
            for idx, ph in enumerate(referenced, start=1):
                asset = by_placeholder[ph]
                src_path = Path(asset.local_path)
                if not src_path.is_file():
                    continue
                ext = src_path.suffix.lower() or ".jpg"
                fname = f"img_{idx:02d}{ext}"
                shutil.copy2(src_path, assets_dir / fname)
                body = body.replace(ph, f"@./_assets/{fname}")

        safe_md = _sanitize_markdown_for_feishu(header_callout + body.strip() + "\n")
        draft_path = stage / "_draft.md"
        draft_path.write_text(safe_md, encoding="utf-8")

        # Case 1: Specific parent_token provided -> docs +create directly under that Wiki node
        if parent:
            res = _run_lark_cli(
                [
                    "docs",
                    "+create",
                    "--as",
                    "user",
                    "--doc-format",
                    "markdown",
                    "--title",
                    clean_title,
                    "--content",
                    "@./_draft.md",
                    "--parent-token",
                    parent,
                    "--format",
                    "json",
                ],
                cwd=str(stage),
                timeout=180,
            )
            return _extract_doc_identifiers(res)

        # Case 2: Default personal Wiki library (no space_id or explicit "my_library")
        if not space or space == "my_library":
            res = _run_lark_cli(
                [
                    "docs",
                    "+create",
                    "--as",
                    "user",
                    "--doc-format",
                    "markdown",
                    "--title",
                    clean_title,
                    "--content",
                    "@./_draft.md",
                    "--parent-position",
                    "my_library",
                    "--format",
                    "json",
                ],
                cwd=str(stage),
                timeout=180,
            )
            return _extract_doc_identifiers(res)

        # Case 3: Specific Wiki space_id root (no parent_token) -> wiki +node-create then non-destructive docs +update append
        node_res = _run_lark_cli(
            [
                "wiki",
                "+node-create",
                "--as",
                "user",
                "--space-id",
                space,
                "--title",
                clean_title,
                "--format",
                "json",
            ],
            cwd=str(stage),
            timeout=60,
        )
        node_token, obj_token, node_url = _extract_doc_identifiers(node_res)
        if not obj_token:
            raise ClipperError(
                "feishu_node_missing_obj_token",
                f"飞书知识空间节点已创建但未返回文档 obj_token：{node_res}",
                platform="feishu",
            )
        upd_res = _run_lark_cli(
            [
                "docs",
                "+update",
                "--as",
                "user",
                "--doc",
                obj_token,
                "--command",
                "append",
                "--doc-format",
                "markdown",
                "--content",
                "@./_draft.md",
                "--format",
                "json",
            ],
            cwd=str(stage),
            timeout=180,
        )
        _, _, upd_url = _extract_doc_identifiers(upd_res)
        return node_token, obj_token, (upd_url or node_url)
