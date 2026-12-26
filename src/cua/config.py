from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    vlm_mode: str = os.getenv("VLM_MODE", "remote")
    vlm_base_url: str = os.getenv("VLM_BASE_URL", "http://192.168.1.8:8080/v1")
    vlm_api_key: str = os.getenv("VLM_API_KEY", "not-needed")
    vlm_model: str = os.getenv("VLM_MODEL", "mlx-community/Qwen3-VL-4B-Instruct-4bit")

    capture_width: int = int(os.getenv("CAPTURE_WIDTH", "768"))
    capture_height: int = int(os.getenv("CAPTURE_HEIGHT", "432"))
    jpeg_quality: int = int(os.getenv("JPEG_QUALITY", "70"))
    target_fps: int = int(os.getenv("TARGET_FPS", "30"))
    diff_threshold: float = float(os.getenv("DIFF_THRESHOLD", "2.0"))

    deepgram_api_key: str = os.getenv("DEEPGRAM_API_KEY", "")
    deepgram_model: str = os.getenv("DEEPGRAM_MODEL", "nova-3")
    dg_language: str = os.getenv("DG_LANGUAGE", "en-US")
    dg_smart_format: bool = os.getenv("DG_SMART_FORMAT", "true").lower() in ("1", "true", "yes")
    dg_numerals: bool = os.getenv("DG_NUMERALS", "true").lower() in ("1", "true", "yes")
    dg_no_delay: bool = os.getenv("DG_NO_DELAY", "true").lower() in ("1", "true", "yes")
    dg_endpointing_ms: int = int(os.getenv("DG_ENDPOINTING_MS", "300"))
    dg_sample_rate: int = int(os.getenv("DG_SAMPLE_RATE", "16000"))

    dry_run: bool = os.getenv("DRY_RUN", "true").lower() in ("1", "true", "yes")

    action_ttl_ms: int = int(os.getenv("ACTION_TTL_MS", "1500"))

    enable_patch_guard: bool = os.getenv("ENABLE_PATCH_GUARD", "true").lower() in ("1", "true", "yes")
    patch_size: int = int(os.getenv("PATCH_SIZE", "64"))
    patch_mae_threshold: float = float(os.getenv("PATCH_MAE_THRESHOLD", "12.0"))

    capture_backend: str = os.getenv("CAPTURE_BACKEND", "mss").lower()

    enable_uia: bool = os.getenv("ENABLE_UIA", "true").lower() in ("1", "true", "yes")
    uia_max_elements: int = int(os.getenv("UIA_MAX_ELEMENTS", "5"))
    uia_poll_interval_s: float = float(os.getenv("UIA_POLL_INTERVAL_S", "0.75"))

SETTINGS = Settings()