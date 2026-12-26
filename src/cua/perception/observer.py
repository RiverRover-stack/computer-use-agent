from __future__ import annotations

import asyncio
import threading
import time
from collections import deque
from dataclasses import replace

import cv2
import mss
import numpy as np

from cua.config import SETTINGS
from cua.state import FrameSnapshot, LatestFrameSlot

DIFF_W, DIFF_H = 160, 90


class ScreenObserver:
    """Dedicated background thread capturing frames and diffing at target FPS."""

    def __init__(
        self,
        slot: LatestFrameSlot,
        on_screen_change: asyncio.Event | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
        target_fps: int = SETTINGS.target_fps,
        diff_threshold: float = SETTINGS.diff_threshold,
        backend: str = SETTINGS.capture_backend,
    ) -> None:
        self.slot = slot
        self.on_screen_change = on_screen_change
        self.loop = loop
        self.target_fps = max(1, target_fps)
        self.diff_threshold = diff_threshold
        self.backend = backend.lower()

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._ref_gray: np.ndarray | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="cua-observer", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def _notify_change(self) -> None:
        if self.on_screen_change is None or self.loop is None:
            return
        try:
            self.loop.call_soon_threadsafe(self.on_screen_change.set)
        except RuntimeError:
            pass  # event loop already closed during shutdown

    def _run(self) -> None:
        if self.backend == "dxcam":
            self._run_dxcam()
        else:
            self._run_mss()

    def _run_mss(self) -> None:
        interval_s = 1.0 / self.target_fps
        frame_id = 0
        frame_times: deque[float] = deque(maxlen=30)
        grab_ms_hist: deque[float] = deque(maxlen=30)
        diff_ms_hist: deque[float] = deque(maxlen=30)

        # mss handle must be created inside the worker thread on Windows
        with mss.mss() as sct:
            monitor = sct.monitors[1]
            self.slot.monitor = dict(monitor)
            next_tick = time.perf_counter()

            while not self._stop_event.is_set():
                t0 = time.perf_counter()
                raw = sct.grab(monitor)
                frame_bgra = np.asarray(raw)
                t1 = time.perf_counter()

                # Downscale before stripping alpha (~93% fewer pixels for cvtColor)
                small_bgra = cv2.resize(
                    frame_bgra,
                    (SETTINGS.capture_width, SETTINGS.capture_height),
                    interpolation=cv2.INTER_LINEAR,
                )
                frame_bgr = cv2.cvtColor(small_bgra, cv2.COLOR_BGRA2BGR)
                gray_small = cv2.cvtColor(
                    cv2.resize(frame_bgr, (DIFF_W, DIFF_H), interpolation=cv2.INTER_AREA),
                    cv2.COLOR_BGR2GRAY,
                )

                if self._ref_gray is None:
                    diff_score = 255.0
                    changed = True
                    self._ref_gray = gray_small
                else:
                    diff_score = float(np.mean(cv2.absdiff(gray_small, self._ref_gray)))
                    changed = diff_score >= self.diff_threshold
                    if changed:
                        self._ref_gray = gray_small

                t2 = time.perf_counter()
                frame_id += 1
                snap = FrameSnapshot(
                    frame_id=frame_id,
                    captured_at=t0,
                    diff_score=diff_score,
                    frame_bgr=frame_bgr,
                    gray_small=gray_small,
                )
                self.slot.update(snap, changed=changed)

                frame_times.append(t2)
                grab_ms_hist.append((t1 - t0) * 1000.0)
                diff_ms_hist.append((t2 - t1) * 1000.0)
                if len(frame_times) >= 2:
                    span = frame_times[-1] - frame_times[0]
                    if span > 0:
                        self.slot.actual_fps = (len(frame_times) - 1) / span
                self.slot.avg_grab_ms = sum(grab_ms_hist) / len(grab_ms_hist)
                self.slot.avg_diff_ms = sum(diff_ms_hist) / len(diff_ms_hist)

                if changed:
                    self._notify_change()

                next_tick += interval_s
                sleep_s = next_tick - time.perf_counter()
                if sleep_s > 0:
                    self._stop_event.wait(sleep_s)
                else:
                    # Behind target FPS; reset deadline instead of burst-catching up
                    next_tick = time.perf_counter()

    def _run_dxcam(self) -> None:
        import dxcam

        # Read monitor bounds once so to_screen_coords() stays identical to mss
        with mss.mss() as sct:
            self.slot.monitor = dict(sct.monitors[1])

        interval_s = 1.0 / self.target_fps
        frame_id = 0
        frame_times: deque[float] = deque(maxlen=30)
        grab_ms_hist: deque[float] = deque(maxlen=30)
        diff_ms_hist: deque[float] = deque(maxlen=30)

        # Request BGRA so we downscale 2880x1620 -> 768x432 before stripping alpha
        camera = dxcam.create(output_idx=0, output_color="BGRA")
        last_snap: FrameSnapshot | None = None
        next_tick = time.perf_counter()

        try:
            while not self._stop_event.is_set():
                t0 = time.perf_counter()
                frame_bgra = camera.grab()
                t1 = time.perf_counter()

                if frame_bgra is None:
                    # Screen unchanged: refresh timestamp on last frame so TTL stays valid
                    if last_snap is not None:
                        refreshed = replace(last_snap, captured_at=t0)
                        last_snap = refreshed
                        self.slot.refresh_latest(refreshed)
                        t2 = time.perf_counter()
                        frame_times.append(t2)
                        grab_ms_hist.append((t1 - t0) * 1000.0)
                        diff_ms_hist.append(0.0)
                        if len(frame_times) >= 2:
                            span = frame_times[-1] - frame_times[0]
                            if span > 0:
                                self.slot.actual_fps = (len(frame_times) - 1) / span
                        self.slot.avg_grab_ms = sum(grab_ms_hist) / len(grab_ms_hist)
                        self.slot.avg_diff_ms = sum(diff_ms_hist) / len(diff_ms_hist)
                else:
                    small_bgra = cv2.resize(
                        frame_bgra,
                        (SETTINGS.capture_width, SETTINGS.capture_height),
                        interpolation=cv2.INTER_LINEAR,
                    )
                    frame_bgr = cv2.cvtColor(small_bgra, cv2.COLOR_BGRA2BGR)
                    gray_small = cv2.cvtColor(
                        cv2.resize(frame_bgr, (DIFF_W, DIFF_H), interpolation=cv2.INTER_AREA),
                        cv2.COLOR_BGR2GRAY,
                    )

                    if self._ref_gray is None:
                        diff_score = 255.0
                        changed = True
                        self._ref_gray = gray_small
                    else:
                        diff_score = float(np.mean(cv2.absdiff(gray_small, self._ref_gray)))
                        changed = diff_score >= self.diff_threshold
                        if changed:
                            self._ref_gray = gray_small

                    t2 = time.perf_counter()
                    frame_id += 1
                    snap = FrameSnapshot(
                        frame_id=frame_id,
                        captured_at=t0,
                        diff_score=diff_score,
                        frame_bgr=frame_bgr,
                        gray_small=gray_small,
                    )
                    last_snap = snap
                    self.slot.update(snap, changed=changed)

                    frame_times.append(t2)
                    grab_ms_hist.append((t1 - t0) * 1000.0)
                    diff_ms_hist.append((t2 - t1) * 1000.0)
                    if len(frame_times) >= 2:
                        span = frame_times[-1] - frame_times[0]
                        if span > 0:
                            self.slot.actual_fps = (len(frame_times) - 1) / span
                    self.slot.avg_grab_ms = sum(grab_ms_hist) / len(grab_ms_hist)
                    self.slot.avg_diff_ms = sum(diff_ms_hist) / len(diff_ms_hist)

                    if changed:
                        self._notify_change()

                next_tick += interval_s
                sleep_s = next_tick - time.perf_counter()
                if sleep_s > 0:
                    self._stop_event.wait(sleep_s)
                else:
                    next_tick = time.perf_counter()
        finally:
            if hasattr(camera, "release"):
                camera.release()
            del camera