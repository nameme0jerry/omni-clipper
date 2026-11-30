"""OCR package exports."""

from __future__ import annotations

from .dispatcher import ensure_macos_vision_binary, ocr_assets, probe_ocr_backend

__all__ = ["ensure_macos_vision_binary", "ocr_assets", "probe_ocr_backend"]
