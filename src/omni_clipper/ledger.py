"""SQLite deduplication and clipping history ledger (~/.omni-clipper/ledger.sqlite3)."""

from __future__ import annotations

import json
import sqlite3
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import get_clipper_home


# Query parameters carrying real content identity on major platforms (must NEVER be stripped).
SEMANTIC_QUERY_KEYS = {
    "v",            # YouTube video ID
    "list",         # YouTube playlist
    "p",            # Bilibili multi-part episode index
    "i",            # Apple Podcasts episode trackId
    "id",           # Generic item/post ID (WeChat Channels preview, HN, etc.)
    "eid",          # Podcast / Finder export ID
    "__biz",        # WeChat Official Account long-form URL identity
    "mid",          # WeChat article mid
    "idx",          # WeChat article idx
    "sn",           # WeChat article signature hash
    "aweme_id",     # Douyin query video ID
    "modal_id",     # Douyin / Xiaohongshu modal post ID
    "note_id",      # Xiaohongshu note ID
}

# Common tracking / share-noise query keys stripped during canonicalization.
TRACKING_PREFIXES = ("utm_", "spm", "from", "isappinstalled", "chksm", "scene", "subscene")
TRACKING_EXACT = {
    "vd_source",
    "share_source",
    "share_medium",
    "share_plat",
    "share_session_id",
    "share_tag",
    "share_from",
    "timestamp",
    "unique_k",
    "xsec_token",
    "xsec_source",
    "app_platform",
    "app_version",
    "share_from_user_hidden",
    "apptime",
    "shareRedId",
    "author_share",
    "xhsshare",
    "feature",
    "si",
    "pp",
}


def canonicalize_source_key(source: str) -> str:
    """Normalize a URL or local path for stable deduplication while preserving episode/page identity."""
    raw = (source or "").strip()
    if not raw:
        return ""
    if not raw.startswith(("http://", "https://")):
        try:
            return Path(raw).expanduser().resolve().as_uri()
        except (OSError, ValueError):
            return raw

    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return raw

    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower().rstrip(".")
    if host == "youtu.be":
        vid = parsed.path.strip("/").split("/")[0]
        if vid:
            return f"https://www.youtube.com/watch?v={vid}"
    if host in ("bilibili.com", "m.bilibili.com"):
        host = "www.bilibili.com"
    if host == "rednote.com" or host.endswith(".rednote.com"):
        host = "www.xiaohongshu.com"

    path = parsed.path or "/"
    if len(path) > 1:
        path = path.rstrip("/")

    kept_pairs = []
    for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False):
        kl = k.lower()
        if k in SEMANTIC_QUERY_KEYS or kl in SEMANTIC_QUERY_KEYS:
            if kl == "p" and v == "1" and "bilibili.com" in host:
                continue
            kept_pairs.append((k, v))
            continue
        if kl in TRACKING_EXACT or any(kl.startswith(p) for p in TRACKING_PREFIXES):
            continue
        if host not in (
            "www.bilibili.com",
            "www.xiaohongshu.com",
            "xiaohongshu.com",
            "www.douyin.com",
            "douyin.com",
            "mp.weixin.qq.com",
            "www.zhihu.com",
            "zhuanlan.zhihu.com",
            "weibo.com",
            "m.weibo.cn",
        ):
            kept_pairs.append((k, v))

    kept_pairs.sort()
    query = urllib.parse.urlencode(kept_pairs)
    return urllib.parse.urlunsplit((scheme, host, path, query, ""))


class ClipLedger:
    """SQLite-backed deduplication and history store across all local and cloud sinks."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = db_path or (get_clipper_home() / "ledger.sqlite3")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS clips (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_key TEXT NOT NULL,
                    original_source TEXT NOT NULL,
                    canonical_url TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    content_kind TEXT NOT NULL,
                    title TEXT NOT NULL,
                    target TEXT NOT NULL,
                    obsidian_path TEXT,
                    feishu_url TEXT,
                    feishu_node_token TEXT,
                    remote_urls_json TEXT,
                    created_at INTEGER NOT NULL
                )
                """
            )
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(clips)").fetchall()}
            if "remote_urls_json" not in cols:
                conn.execute("ALTER TABLE clips ADD COLUMN remote_urls_json TEXT")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_clips_source_key ON clips(source_key)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_clips_canonical ON clips(canonical_url)")

    def find_existing(self, source: str, canonical_url: str = "") -> List[Dict[str, Any]]:
        key1 = canonicalize_source_key(source)
        key2 = canonicalize_source_key(canonical_url) if canonical_url else key1
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM clips
                WHERE source_key IN (?, ?) OR canonical_url IN (?, ?)
                ORDER BY created_at DESC
                LIMIT 10
                """,
                (key1, key2, key1, key2),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            if d.get("remote_urls_json"):
                try:
                    d["remote_urls"] = json.loads(d["remote_urls_json"])
                except ValueError:
                    d["remote_urls"] = {}
            out.append(d)
        return out

    def record(
        self,
        *,
        original_source: str,
        canonical_url: str,
        platform: str,
        content_kind: str,
        title: str,
        target: str,
        obsidian_path: Optional[str] = None,
        feishu_url: Optional[str] = None,
        feishu_node_token: Optional[str] = None,
        remote_urls: Optional[Dict[str, str]] = None,
    ) -> int:
        source_key = canonicalize_source_key(canonical_url or original_source)
        canon = canonicalize_source_key(canonical_url) if canonical_url else source_key
        now = int(time.time())
        urls_json = json.dumps(remote_urls or {}, ensure_ascii=False) if remote_urls else None
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO clips (
                    source_key, original_source, canonical_url, platform, content_kind,
                    title, target, obsidian_path, feishu_url, feishu_node_token, remote_urls_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source_key,
                    original_source,
                    canon,
                    platform,
                    content_kind,
                    title,
                    target,
                    obsidian_path,
                    feishu_url,
                    feishu_node_token,
                    urls_json,
                    now,
                ),
            )
            return int(cur.lastrowid or 0)

    def list_recent(self, limit: int = 20) -> List[Dict[str, Any]]:
        limit = max(1, min(int(limit), 100))
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM clips ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]
