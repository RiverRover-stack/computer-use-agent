from __future__ import annotations

import ctypes
import re
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass

from cua.config import SETTINGS
from cua.state import LatestFrameSlot

_STOPWORDS = {
    "a", "an", "and", "at", "button", "click", "double", "file", "for",
    "go", "in", "item", "left", "menu", "on", "open", "please", "right",
    "scroll", "select", "tab", "the", "this", "to", "top", "with",
}

_CONTROL_TYPE_LABELS = {
    50000: "button",
    50004: "edit",
    50005: "link",
    50007: "list_item",
    50011: "menu_item",
    50019: "tab",
    50024: "tree_item",
}

_MAX_NAME_LEN = 60


@dataclass(frozen=True)
class UIElement:
    name: str
    control_type: str
    x: int  # normalized [0, 1000]
    y: int  # normalized [0, 1000]


@dataclass(frozen=True)
class UIContextSnapshot:
    window_title: str
    elements: tuple[UIElement, ...]
    updated_at: float
    scan_ms: float


def _extract_query_terms(intent_text: str) -> tuple[list[str], list[str]]:
    """Return (full_terms_with_dots, sub_tokens) with stopwords removed."""
    low = intent_text.lower()
    full_terms = [
        t for t in re.findall(r"[a-z0-9_.\-]+", low)
        if t.strip("._-") and t.strip("._-") not in _STOPWORDS
    ]
    full_terms = [t.strip(".,!?;:") for t in full_terms]
    full_terms = [t for t in full_terms if t and t not in _STOPWORDS]

    sub_tokens: list[str] = []
    for t in full_terms:
        for part in re.split(r"[._\-]+", t):
            if len(part) >= 2 and part not in _STOPWORDS and part not in sub_tokens:
                sub_tokens.append(part)
    return full_terms, sub_tokens


def _score_element(el: UIElement, full_terms: list[str], sub_tokens: list[str]) -> int:
    name_low = el.name.lower()
    name_compact = re.sub(r"[_\-\s]+", "", name_low)
    name_tokens = set(re.findall(r"[a-z0-9_.\-]+", name_low))
    name_sub_tokens = set(re.split(r"[^a-z0-9]+", name_low))

    score = 0
    for term in full_terms:
        term_compact = re.sub(r"[_\-\s]+", "", term)
        if name_low == term or term in name_tokens or (len(term_compact) >= 4 and name_compact == term_compact):
            score += 100
        elif len(term) >= 3 and (term in name_low or (len(term_compact) >= 5 and term_compact in name_compact)):
            score += 60

    for tok in sub_tokens:
        if tok in name_sub_tokens:
            score += 20
        elif len(tok) >= 4 and tok in name_low:
            score += 10

    if score > 0 and el.control_type in ("tree_item", "tab", "list_item"):
        score += 2
    return score


def rank_elements(
    elements: tuple[UIElement, ...] | list[UIElement],
    intent_text: str,
    max_elements: int = SETTINGS.uia_max_elements,
) -> list[tuple[UIElement, int]]:
    """Rank visible UI elements by relevance to intent_text."""
    if not elements or max_elements <= 0:
        return []
    full_terms, sub_tokens = _extract_query_terms(intent_text)
    scored = [
        (_score_element(el, full_terms, sub_tokens), idx, el)
        for idx, el in enumerate(elements)
    ]
    scored.sort(key=lambda item: (-item[0], len(item[2].name), item[1]))
    return [(el, score) for score, _idx, el in scored[:max_elements]]


def _clean_name(raw: str | None) -> str:
    if not raw:
        return ""
    cleaned = " ".join(raw.split())
    if len(cleaned) > _MAX_NAME_LEN:
        cleaned = cleaned[: _MAX_NAME_LEN - 1].rstrip() + "…"
    return cleaned


class LatestUIContext:
    """Thread-safe single-slot cache for the latest UI Automation snapshot."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._latest: UIContextSnapshot | None = None
        self.scans: int = 0
        self.errors: int = 0
        self.last_scan_ms: float = 0.0
        self.avg_scan_ms: float = 0.0
        self._scan_hist: deque[float] = deque(maxlen=20)
        self.last_error: str = ""

    def update(self, snap: UIContextSnapshot) -> None:
        with self._lock:
            self._latest = snap
            self.scans += 1
            self.last_scan_ms = snap.scan_ms
            self._scan_hist.append(snap.scan_ms)
            self.avg_scan_ms = sum(self._scan_hist) / len(self._scan_hist)

    def record_error(self, err: str) -> None:
        with self._lock:
            self.errors += 1
            self.last_error = err

    def get_latest(self) -> UIContextSnapshot | None:
        with self._lock:
            return self._latest

    def format_hint(
        self, intent_text: str, max_elements: int = SETTINGS.uia_max_elements
    ) -> tuple[str, list[UIElement]]:
        """Build a tiny prompt hint containing only matching elements (keeps TTFT low)."""
        snap = self.get_latest()
        if snap is None:
            return "", []

        # Skip UIA hint on pure scroll/noop intents to avoid extra prefill tokens
        intent_low = intent_text.lower()
        if re.search(r"\b(scroll|page\s+up|page\s+down|noop|do\s+nothing)\b", intent_low):
            return "", []

        ranked = rank_elements(snap.elements, intent_text, max_elements=max_elements)
        matched = [el for el, score in ranked if score >= 20]
        if not matched:
            return "", []

        lines = ["UI matches [x,y]:"]
        for el in matched:
            lines.append(f"{el.name} ({el.control_type}) [{el.x},{el.y}]")
        return "\n".join(lines), matched

    def stats(self) -> dict:
        with self._lock:
            return {
                "scans": self.scans,
                "errors": self.errors,
                "elements": len(self._latest.elements) if self._latest else 0,
                "avg_scan_ms": round(self.avg_scan_ms, 1),
                "last_scan_ms": round(self.last_scan_ms, 1),
                "window": _clean_name(self._latest.window_title) if self._latest else "",
                "last_error": self.last_error,
            }


def _get_window_title(hwnd: int) -> str:
    length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    ctypes.windll.user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value.strip()


class UIAutomationObserver:
    """Background daemon thread caching foreground window UI elements via UIA COM."""

    def __init__(
        self,
        frame_slot: LatestFrameSlot,
        ui_context: LatestUIContext,
        poll_interval_s: float = SETTINGS.uia_poll_interval_s,
    ) -> None:
        self.frame_slot = frame_slot
        self.ui_context = ui_context
        self.poll_interval_s = max(0.2, poll_interval_s)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._error_logged = False

    def start(self) -> None:
        if sys.platform != "win32":
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="cua-uia", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def _run(self) -> None:
        import comtypes
        from comtypes.client import CreateObject, GetModule

        comtypes.CoInitialize()
        try:
            GetModule("UIAutomationCore.dll")
            from comtypes.gen import UIAutomationClient as uia

            auto = CreateObject(uia.CUIAutomation, interface=uia.IUIAutomation)

            # Build OR condition for interactive/labeled control types in one C++ traversal
            cond = None
            for ct_id in _CONTROL_TYPE_LABELS:
                c = auto.CreatePropertyCondition(uia.UIA_ControlTypePropertyId, ct_id)
                cond = c if cond is None else auto.CreateOrCondition(cond, c)

            # Batch-fetch properties per element to minimize cross-process COM IPC
            cache_req = auto.CreateCacheRequest()
            cache_req.AddProperty(uia.UIA_NamePropertyId)
            cache_req.AddProperty(uia.UIA_BoundingRectanglePropertyId)
            cache_req.AddProperty(uia.UIA_IsOffscreenPropertyId)
            cache_req.AddProperty(uia.UIA_ControlTypePropertyId)

            while not self._stop_event.is_set():
                mon = self.frame_slot.monitor
                if not mon:
                    self._stop_event.wait(0.1)
                    continue

                t0 = time.perf_counter()
                try:
                    snap = self._scan_foreground(auto, uia, cond, cache_req, mon, t0)
                    if snap is not None:
                        self.ui_context.update(snap)
                        self._error_logged = False
                except Exception as exc:
                    msg = f"{type(exc).__name__}: {exc}"
                    self.ui_context.record_error(msg)
                    if not self._error_logged:
                        print(f"    [UIA_WARN] {msg}")
                        self._error_logged = True
                    self._stop_event.wait(1.0)
                    continue

                elapsed = time.perf_counter() - t0
                sleep_s = self.poll_interval_s - elapsed
                if sleep_s > 0:
                    self._stop_event.wait(sleep_s)
        finally:
            comtypes.CoUninitialize()

    def _scan_foreground(
        self, auto, uia, cond, cache_req, mon: dict, t0: float
    ) -> UIContextSnapshot | None:
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        if not hwnd:
            return None

        title = _get_window_title(hwnd)
        root = auto.ElementFromHandle(hwnd)
        found = root.FindAllBuildCache(uia.TreeScope_Descendants, cond, cache_req)

        left = mon["left"]
        top = mon["top"]
        width = max(1, mon["width"])
        height = max(1, mon["height"])

        elements: list[UIElement] = []
        seen: set[tuple[str, int, int]] = set()
        count = found.Length

        for i in range(count):
            try:
                el = found.GetElement(i)
                if el.CachedIsOffscreen:
                    continue
                name = _clean_name(el.CachedName)
                if not name:
                    continue
                rect = el.CachedBoundingRectangle
                rw = rect.right - rect.left
                rh = rect.bottom - rect.top
                if rw <= 2 or rh <= 2:
                    continue

                cx = rect.left + rw * 0.5
                cy = rect.top + rh * 0.5
                if cx < left or cx > left + width or cy < top or cy > top + height:
                    continue

                nx = max(0, min(1000, round(((cx - left) / width) * 1000.0)))
                ny = max(0, min(1000, round(((cy - top) / height) * 1000.0)))
                dedup_key = (name.lower(), nx // 5, ny // 5)
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)

                ct_label = _CONTROL_TYPE_LABELS.get(el.CachedControlType, "element")
                elements.append(UIElement(name=name, control_type=ct_label, x=nx, y=ny))
            except Exception:
                continue

        scan_ms = (time.perf_counter() - t0) * 1000.0
        return UIContextSnapshot(
            window_title=title,
            elements=tuple(elements),
            updated_at=time.perf_counter(),
            scan_ms=scan_ms,
        )
