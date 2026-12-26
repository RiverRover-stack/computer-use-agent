"""
Holds single slot conflating buffer state which means it drops intermediate frames
"""

from __future__ import annotations

import asyncio
import base64
import re
import threading
import time
from dataclasses import dataclass, field

import cv2
import numpy as np


@dataclass
class FrameSnapshot:
    frame_id: int
    captured_at: float          # time.perf_counter()
    diff_score: float
    frame_bgr: np.ndarray       # shape (capture_h, capture_w, 3), uint8
    gray_small: np.ndarray      # shape (90, 160), uint8
    _jpeg_cache: tuple[str, float, float] | None = field(default=None, repr=False)
    _encode_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def get_jpeg_b64(self, quality: int = 70) -> tuple[str, float, float]:
        """Lazy JPEG+Base64 encode, cached per frame. Returns (b64, enc_ms, size_kb)."""
        if self._jpeg_cache is not None:
            return self._jpeg_cache
        with self._encode_lock:
            if self._jpeg_cache is not None:
                return self._jpeg_cache
            t0 = time.perf_counter()
            ok, buf = cv2.imencode(
                ".jpg", self.frame_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), quality]
            )
            if not ok:
                raise RuntimeError("cv2.imencode failed")
            data = buf.tobytes()
            b64 = base64.b64encode(data).decode("ascii")
            enc_ms = (time.perf_counter() - t0) * 1000.0
            self._jpeg_cache = (b64, enc_ms, len(data) / 1024.0)
            return self._jpeg_cache


class LatestFrameSlot:
    """Thread-safe single-slot conflating buffer (never builds a backlog)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._latest: FrameSnapshot | None = None
        self._consumed_id: int = 0
        self.monitor: dict = {}

        # Backpressure & health counters
        self.total_captured: int = 0
        self.total_changed: int = 0
        self.overwritten_unconsumed: int = 0
        self.actual_fps: float = 0.0
        self.avg_grab_ms: float = 0.0
        self.avg_diff_ms: float = 0.0

    def refresh_latest(self, snap: FrameSnapshot) -> None:
        with self._lock:
            self._latest = snap

    def update(self, snapshot: FrameSnapshot, changed: bool) -> None:
        with self._lock:
            if self._latest is not None and self._latest.frame_id > self._consumed_id:
                self.overwritten_unconsumed += 1
            self._latest = snapshot
            self.total_captured += 1
            if changed:
                self.total_changed += 1

    def get_latest(self, mark_consumed: bool = False) -> FrameSnapshot | None:
        with self._lock:
            if self._latest is None:
                return None
            if mark_consumed:
                self._consumed_id = self._latest.frame_id
            return self._latest

    def stats(self) -> dict:
        with self._lock:
            return {
                "captured": self.total_captured,
                "changed": self.total_changed,
                "overwritten": self.overwritten_unconsumed,
                "actual_fps": round(self.actual_fps, 1),
                "avg_grab_ms": round(self.avg_grab_ms, 1),
                "avg_diff_ms": round(self.avg_diff_ms, 2),
                "last_diff": round(self._latest.diff_score, 2) if self._latest else 0.0,
            }


FILLER_UTTERANCES = {
    "ok", "okay", "yeah", "yep", "yes", "no", "uh", "um", "hmm", "hm",
    "ah", "oh", "right", "fine", "alright",
}

INTERRUPT_UTTERANCES = {"no", "stop", "wait", "cancel", "abort", "pause"}


def _clean_utterance(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\s]", "", text.lower()).strip()
    return re.sub(r"\s+", " ", cleaned)


def is_filler_utterance(text: str) -> bool:
    cleaned = _clean_utterance(text)
    return (not cleaned) or (cleaned in FILLER_UTTERANCES)


def is_barge_in_text(text: str) -> bool:
    cleaned = _clean_utterance(text)
    return bool(cleaned) and ((cleaned not in FILLER_UTTERANCES) or (cleaned in INTERRUPT_UTTERANCES))

@dataclass
class IntentSnapshot:
    epoch_id: int
    text: str
    is_final: bool
    speech_final: bool
    updated_at: float
    stt_tail_ms: float = 0.0
    trigger_source: str = ""
    ignored_filler: bool = False


class IntentState:
    """Asyncio-owned state for live transcripts and epoch-based barge-in cancellation."""

    def __init__(self) -> None:
        self.epoch_id: int = 0
        self.current: IntentSnapshot | None = None
        self.is_speaking: bool = False
        self.barge_in_count: int = 0
        self.inference_active: bool = False
        self.on_change: asyncio.Event = asyncio.Event()
        self.on_barge_in: asyncio.Event = asyncio.Event()

    def on_speech_started(self) -> int:
        if not self.is_speaking:
            self.is_speaking = True
            self.epoch_id += 1
        return self.epoch_id

    def update_transcript(
        self, text: str, is_final: bool, speech_final: bool, stt_tail_ms: float = 0.0, trigger_source: str = ""
    ) -> IntentSnapshot:
        barge_in_worthy = is_barge_in_text(text)
        if not self.is_speaking and barge_in_worthy:
            self.on_speech_started()

        if self.inference_active and barge_in_worthy and not self.on_barge_in.is_set():
            self.barge_in_count += 1
            self.on_barge_in.set()

        filler = bool(speech_final and text and is_filler_utterance(text))
        snap = IntentSnapshot(
            epoch_id=self.epoch_id,
            text=text,
            is_final=is_final,
            speech_final=speech_final,
            updated_at=time.perf_counter(),
            stt_tail_ms=stt_tail_ms,
            trigger_source=trigger_source,
            ignored_filler=filler,
        )
        self.current = snap

        if speech_final:
            self.is_speaking = False
            if text and not filler:
                self.on_change.set()
        return snap