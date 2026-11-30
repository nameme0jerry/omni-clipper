"""Core data models and structured error contracts for OmniClipper."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


class ClipperError(RuntimeError):
    """Structured operational error with machine-readable code and next-step remediation."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        platform: str = "unknown",
        next_actions: Optional[List[str]] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.platform = platform
        self.next_actions = list(next_actions or [])
        self.details = dict(details or {})

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": False,
            "error": self.message,
            "error_code": self.code,
            "platform": self.platform,
            "next_actions": self.next_actions,
            "details": self.details,
        }


@dataclass
class AssetItem:
    """One downloaded local asset (anti-hotlink image, cover, or carousel slide)."""

    asset_id: str  # e.g. "img_01.jpg"
    placeholder: str  # e.g. "asset://img_01.jpg"
    local_path: str
    original_url: str
    kind: str = "image"  # "image" | "cover" | "carousel"
    alt: str = ""
    ocr_text: str = ""
    ocr_engine: str = ""
    bytes_size: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AssetItem":
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


@dataclass
class TranscriptSegment:
    """One timed subtitle or ASR segment."""

    start: float
    end: float
    text: str

    def to_dict(self) -> Dict[str, Any]:
        return {"start": round(float(self.start), 2), "end": round(float(self.end), 2), "text": self.text}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TranscriptSegment":
        return cls(
            start=float(data.get("start", 0.0)),
            end=float(data.get("end", 0.0)),
            text=str(data.get("text", "")),
        )


@dataclass
class TranscriptPayload:
    """Complete timed transcript produced by subtitles or Whisper ASR."""

    segments: List[TranscriptSegment]
    full_text: str
    language: Optional[str] = None
    duration_sec: float = 0.0
    source_kind: str = "whisper"
    model_size: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "segments": [s.to_dict() for s in self.segments],
            "full_text": self.full_text,
            "language": self.language,
            "duration_sec": round(float(self.duration_sec), 2),
            "source_kind": self.source_kind,
            "model_size": self.model_size,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TranscriptPayload":
        return cls(
            segments=[TranscriptSegment.from_dict(x) for x in data.get("segments", [])],
            full_text=str(data.get("full_text", "")),
            language=data.get("language"),
            duration_sec=float(data.get("duration_sec") or 0.0),
            source_kind=str(data.get("source_kind", "whisper")),
            model_size=data.get("model_size"),
        )


@dataclass
class ExtractorResult:
    """Normalized extraction payload stored in staging/<job_id>/manifest.json."""

    job_id: str
    platform: str
    content_kind: str  # "article" | "image_note" | "video" | "podcast"
    source_url: str
    canonical_url: str
    title: str
    author: str = ""
    published_at: str = ""
    raw_markdown: str = ""
    shownotes_markdown: str = ""
    assets: List[AssetItem] = field(default_factory=list)
    transcript: Optional[TranscriptPayload] = None
    ocr_status: str = "not_applicable"  # "not_applicable" | "completed_local" | "delegate_to_host_vision"
    warnings: List[str] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)
    metrics: Dict[str, Any] = field(default_factory=dict)
    staging_dir: str = ""
    audio_path: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "job_id": self.job_id,
            "platform": self.platform,
            "content_kind": self.content_kind,
            "source_url": self.source_url,
            "canonical_url": self.canonical_url,
            "title": self.title,
            "author": self.author,
            "published_at": self.published_at,
            "raw_markdown": self.raw_markdown,
            "shownotes_markdown": self.shownotes_markdown,
            "assets": [a.to_dict() for a in self.assets],
            "transcript": self.transcript.to_dict() if self.transcript else None,
            "ocr_status": self.ocr_status,
            "warnings": list(self.warnings),
            "tags": list(self.tags),
            "metrics": dict(self.metrics),
            "staging_dir": self.staging_dir,
            "audio_path": self.audio_path,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ExtractorResult":
        tr = data.get("transcript")
        return cls(
            job_id=str(data["job_id"]),
            platform=str(data["platform"]),
            content_kind=str(data["content_kind"]),
            source_url=str(data["source_url"]),
            canonical_url=str(data.get("canonical_url") or data["source_url"]),
            title=str(data.get("title") or "未命名内容"),
            author=str(data.get("author") or ""),
            published_at=str(data.get("published_at") or ""),
            raw_markdown=str(data.get("raw_markdown") or ""),
            shownotes_markdown=str(data.get("shownotes_markdown") or ""),
            assets=[AssetItem.from_dict(x) for x in data.get("assets", [])],
            transcript=TranscriptPayload.from_dict(tr) if isinstance(tr, dict) else None,
            ocr_status=str(data.get("ocr_status") or "not_applicable"),
            warnings=list(data.get("warnings") or []),
            tags=list(data.get("tags") or []),
            metrics=dict(data.get("metrics") or {}),
            staging_dir=str(data.get("staging_dir") or ""),
            audio_path=data.get("audio_path"),
        )


@dataclass
class SaveResult:
    """Outcome of archiving a verified note into one or more user-selected destinations."""

    ok: bool = True
    job_id: str = ""
    target: str = "obsidian"
    targets: List[str] = field(default_factory=list)
    obsidian_path: Optional[str] = None
    obsidian_assets_saved: int = 0
    feishu_node_token: Optional[str] = None
    feishu_doc_id: Optional[str] = None
    feishu_url: Optional[str] = None
    notion_page_id: Optional[str] = None
    notion_url: Optional[str] = None
    wecom_doc_id: Optional[str] = None
    wecom_url: Optional[str] = None
    dingtalk_doc_id: Optional[str] = None
    dingtalk_url: Optional[str] = None
    sink_results: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    verification: Dict[str, Any] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
