"""User-scoped configuration management (~/.omni-clipper/config.json) with multi-sink target routing."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union


SUPPORTED_SINKS = ("obsidian", "feishu", "notion", "wecom_doc", "dingtalk_doc")
# Backward compatibility + common shorthand aliases
SINK_ALIASES: Dict[str, List[str]] = {
    "obsidian": ["obsidian"],
    "feishu": ["feishu"],
    "lark": ["feishu"],
    "飞书": ["feishu"],
    "飞书文档": ["feishu"],
    "飞书知识库": ["feishu"],
    "notion": ["notion"],
    "wecom_doc": ["wecom_doc"],
    "wecom": ["wecom_doc"],
    "wedoc": ["wecom_doc"],
    "企业微信": ["wecom_doc"],
    "企业微信文档": ["wecom_doc"],
    "微文档": ["wecom_doc"],
    "dingtalk_doc": ["dingtalk_doc"],
    "dingtalk": ["dingtalk_doc"],
    "alidoc": ["dingtalk_doc"],
    "钉钉": ["dingtalk_doc"],
    "钉钉文档": ["dingtalk_doc"],
    "钉钉知识库": ["dingtalk_doc"],
    "both": ["obsidian", "feishu"],
}
SINK_LABELS: Dict[str, str] = {
    "obsidian": "Obsidian 本地知识库",
    "feishu": "飞书云文档 / 知识库",
    "notion": "Notion 页面 / 数据库",
    "wecom_doc": "企业微信文档（微文档）",
    "dingtalk_doc": "钉钉文档 / 知识库",
}

VALID_TARGETS = (*SUPPORTED_SINKS, "both")
VALID_VIDEO_MODES = ("summary_and_transcript", "summary_only")

SECRET_FIELDS = {
    "notion_api_key",
    "wecom_corp_secret",
    "dingtalk_app_secret",
}


def parse_target_sinks(raw: Union[str, Sequence[str], None], *, fallback: str = "obsidian") -> List[str]:
    """
    Parse a single sink name, alias, comma-separated string (`"obsidian,notion"`), or list of sink names
    into a deduplicated ordered list of canonical sink keys from `SUPPORTED_SINKS`.
    Raises `ValueError` if any token is unknown.
    """
    if raw is None:
        tokens = [t.strip() for t in fallback.replace("+", ",").split(",") if t.strip()]
    elif isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned:
            cleaned = fallback
        tokens = [t.strip() for t in cleaned.replace("+", ",").replace("，", ",").split(",") if t.strip()]
    else:
        tokens = []
        for item in raw:
            for sub in str(item).replace("+", ",").replace("，", ",").split(","):
                if sub.strip():
                    tokens.append(sub.strip())
        if not tokens:
            tokens = [fallback]

    resolved: List[str] = []
    for tok in tokens:
        key = tok.lower()
        mapped = SINK_ALIASES.get(key) or SINK_ALIASES.get(tok)
        if not mapped:
            raise ValueError(
                f"不支持的归档目标 {tok!r}；可选目标：{', '.join(SUPPORTED_SINKS)}（支持逗号组合如 'obsidian,notion'）"
            )
        for s in mapped:
            if s not in resolved:
                resolved.append(s)
    return resolved


def normalize_target_string(raw: Union[str, Sequence[str], None], *, fallback: str = "obsidian") -> str:
    sinks = parse_target_sinks(raw, fallback=fallback)
    return ",".join(sinks)


def _mask_secret(val: str) -> str:
    s = (val or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "****"
    return f"{s[:4]}****{s[-4:]}"


def get_clipper_home() -> Path:
    """Resolve ~/.omni-clipper (or %USERPROFILE%\\.omni-clipper on Windows; overridable via OMNI_CLIPPER_HOME)."""
    env_home = os.environ.get("OMNI_CLIPPER_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".omni-clipper").resolve()


@dataclass
class ClipperConfig:
    """Persistent user preferences stored outside the open-source repository."""

    # General & Obsidian
    obsidian_root: str = ""
    assets_dirname: str = "_assets"
    default_target: str = "obsidian"  # Any sink or comma-separated sinks e.g. "obsidian", "notion", "obsidian,feishu"
    default_video_mode: str = "summary_and_transcript"  # "summary_and_transcript" | "summary_only"
    default_whisper_model: str = "medium"
    default_whisper_backend: str = "auto"  # "auto" | "mlx" | "faster-whisper"

    # Feishu (via official lark-cli)
    feishu_default_space_id: str = ""
    feishu_default_parent_token: str = ""

    # Notion (via official Notion REST API)
    notion_api_key: str = ""
    notion_default_parent_id: str = ""  # Page ID/URL or Database ID/URL

    # WeCom Docs / 企业微信微文档 (via official WeDoc OpenAPI)
    wecom_corp_id: str = ""
    wecom_corp_secret: str = ""
    wecom_default_space_id: str = ""
    wecom_default_father_id: str = ""
    wecom_admin_users: str = ""  # Comma-separated WeCom UserIDs granted admin access to created docs

    # DingTalk Docs / 钉钉文档与知识库 (via official DingTalk Docs OpenAPI)
    dingtalk_app_key: str = ""
    dingtalk_app_secret: str = ""
    dingtalk_operator_id: str = ""  # Operator unionId
    dingtalk_default_workspace_id: str = ""
    dingtalk_default_parent_node_id: str = ""

    def resolved_obsidian_root(self) -> Optional[Path]:
        env_override = os.environ.get("OMNI_CLIPPER_OBSIDIAN_ROOT", "").strip()
        raw = env_override or self.obsidian_root.strip()
        if not raw:
            return None
        return Path(raw).expanduser()

    def resolved_notion_api_key(self) -> str:
        return (
            os.environ.get("NOTION_API_KEY", "").strip()
            or os.environ.get("NOTION_TOKEN", "").strip()
            or self.notion_api_key.strip()
        )

    def resolved_wecom_credentials(self) -> tuple[str, str]:
        cid = os.environ.get("WECOM_CORP_ID", "").strip() or self.wecom_corp_id.strip()
        sec = os.environ.get("WECOM_CORP_SECRET", "").strip() or self.wecom_corp_secret.strip()
        return cid, sec

    def resolved_dingtalk_credentials(self) -> tuple[str, str, str]:
        ak = os.environ.get("DINGTALK_APP_KEY", "").strip() or self.dingtalk_app_key.strip()
        sk = os.environ.get("DINGTALK_APP_SECRET", "").strip() or self.dingtalk_app_secret.strip()
        op = os.environ.get("DINGTALK_OPERATOR_ID", "").strip() or self.dingtalk_operator_id.strip()
        return ak, sk, op

    def validate(self) -> None:
        # Validate default_target (supports single sink, "both", or comma-separated multi-sink)
        parse_target_sinks(self.default_target)
        if self.default_video_mode not in VALID_VIDEO_MODES:
            raise ValueError(f"default_video_mode must be one of {VALID_VIDEO_MODES}, got {self.default_video_mode!r}")
        if not self.assets_dirname or "/" in self.assets_dirname or "\\" in self.assets_dirname:
            raise ValueError("assets_dirname must be a single directory name (e.g. '_assets')")

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def to_masked_dict(self) -> Dict[str, Any]:
        raw = asdict(self)
        for k in SECRET_FIELDS:
            if raw.get(k):
                raw[k] = _mask_secret(str(raw[k]))
        return raw


def config_path(home: Optional[Path] = None) -> Path:
    base = home or get_clipper_home()
    return base / "config.json"


def load_config(home: Optional[Path] = None) -> ClipperConfig:
    path = config_path(home)
    if not path.is_file():
        cfg = ClipperConfig()
    else:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        allowed = {k: v for k, v in raw.items() if k in ClipperConfig.__dataclass_fields__ and v is not None}
        cfg = ClipperConfig(**allowed)
    env_obs = os.environ.get("OMNI_CLIPPER_OBSIDIAN_ROOT", "").strip()
    if env_obs and not cfg.obsidian_root:
        cfg.obsidian_root = env_obs
    return cfg


def save_config(cfg: ClipperConfig, home: Optional[Path] = None) -> Path:
    cfg.validate()
    base = home or get_clipper_home()
    base.mkdir(parents=True, exist_ok=True)
    target = base / "config.json"
    fd, tmp_name = tempfile.mkstemp(prefix=".config.", suffix=".json", dir=str(base))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(cfg.to_dict(), fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        if sys.platform != "win32":
            try:
                os.chmod(tmp_name, 0o600)
            except OSError:
                pass
        os.replace(tmp_name, target)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    return target


def infer_default_target(
    obsidian_root: str = "",
    feishu_ready: bool = False,
    *,
    notion_ready: bool = False,
    wecom_ready: bool = False,
    dingtalk_ready: bool = False,
) -> str:
    """Pick a safe default_target based on whichever destination(s) the user has configured."""
    if obsidian_root and obsidian_root.strip():
        return "obsidian"
    if feishu_ready:
        return "feishu"
    if notion_ready:
        return "notion"
    if wecom_ready:
        return "wecom_doc"
    if dingtalk_ready:
        return "dingtalk_doc"
    return "obsidian"
