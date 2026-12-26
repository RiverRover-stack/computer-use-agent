from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

import cv2
import numpy as np
from pynput.keyboard import Controller as KeyboardController
from pynput.mouse import Button
from pynput.mouse import Controller as MouseController

from cua.config import SETTINGS
from cua.inference.engine import ActionCommand
from cua.state import IntentState, LatestFrameSlot

MAX_SCROLL_STEP = 10


class ActionExecutor:
    """Validates epoch_id + frame TTL before scaling [0, 1000] coords and acting."""

    def __init__(
        self,
        actions_queue: asyncio.Queue[ActionCommand],
        intent_state: IntentState,
        frame_slot: LatestFrameSlot,
        action_ttl_ms: int = SETTINGS.action_ttl_ms,
        on_result: Callable[[dict], None] | None = None,
    ) -> None:
        self.actions_queue = actions_queue
        self.intent_state = intent_state
        self.frame_slot = frame_slot
        self.action_ttl_ms = action_ttl_ms
        self.on_result = on_result

        self._mouse = MouseController()
        self._keyboard = KeyboardController()

        self.executed_count = 0
        self.stale_epoch_aborted = 0
        self.stale_ttl_aborted = 0
        self.stale_visual_aborted = 0

    async def run(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            get_task = asyncio.create_task(self.actions_queue.get())
            stop_task = asyncio.create_task(stop_event.wait())
            _done, pending = await asyncio.wait(
                {get_task, stop_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for p in pending:
                p.cancel()
            for p in pending:
                try:
                    await p
                except (asyncio.CancelledError, Exception):
                    pass

            if stop_event.is_set():
                break

            cmd = get_task.result()
            self._process(cmd)

    def _process(self, cmd: ActionCommand) -> None:
        t_exec_start = time.perf_counter()
        frame_age_ms = (t_exec_start - cmd.frame_captured_at) * 1000.0
        stale_reason = ""
        patch_mae: float | None = None

        if cmd.epoch_id != self.intent_state.epoch_id:
            stale_reason = "epoch_mismatch"
            self.stale_epoch_aborted += 1
        elif frame_age_ms > self.action_ttl_ms:
            stale_reason = "ttl_exceeded"
            self.stale_ttl_aborted += 1

        if (
            not stale_reason
            and SETTINGS.enable_patch_guard
            and cmd.frame_bgr is not None
            and cmd.action.action in ("click", "double_click", "right_click")
            and cmd.action.x is not None
            and cmd.action.y is not None
        ):
            latest = self.frame_slot.get_latest(mark_consumed=False)
            if latest is not None and latest.frame_id != cmd.frame_id:
                patch_mae = self._patch_mae(
                    cmd.frame_bgr,
                    latest.frame_bgr,
                    cmd.action.x,
                    cmd.action.y,
                    SETTINGS.patch_size,
                )
                if patch_mae > SETTINGS.patch_mae_threshold:
                    stale_reason = "visual_shift"
                    self.stale_visual_aborted += 1

        if stale_reason:
            mae_str = f" | patch_mae={patch_mae:.1f}" if patch_mae is not None else ""
            print(
                f"    [STALE_DROP:{stale_reason}] epoch={cmd.epoch_id} "
                f"(curr={self.intent_state.epoch_id}) | frame_age={frame_age_ms:.0f}ms{mae_str}"
            )
        else:
            self._act(cmd)
            self.executed_count += 1

        t_done = time.perf_counter()
        result = {
            "epoch_id": cmd.epoch_id,
            "intent": cmd.intent_text,
            "action": cmd.action.model_dump(exclude_none=True),
            "t_capture_ms": 0.0,  # backgrounded inside observe()
            "t_encode_ms": round(cmd.t_encode_ms, 1),
            "t_stt_ms": round(cmd.t_stt_ms, 1) if cmd.t_stt_ms is not None else None,
            "t_ttft_ms": round(cmd.t_ttft_ms, 1),
            "t_first_cmd_ms": round(cmd.t_first_cmd_ms, 1),
            "t_exec_ms": round((t_done - t_exec_start) * 1000.0, 2),
            "t_total_ms": round((t_done - cmd.intent_ready_at) * 1000.0, 1),
            "frame_age_ms": round(frame_age_ms, 1),
            "payload_kb": round(cmd.payload_kb, 1),
            "patch_mae": round(patch_mae, 2) if patch_mae is not None else None,
            "parse_ok": True,
            "stale_aborted": bool(stale_reason),
            "stale_reason": stale_reason,
            "is_first_cmd": cmd.is_first_cmd,
            "raw_output": cmd.raw_line,
        }
        if self.on_result:
            self.on_result(result)

    def _act(self, cmd: ActionCommand) -> None:
        act = cmd.action
        mon = self.frame_slot.monitor
        if act.action in ("click", "double_click", "right_click") and mon:
            sx, sy = act.to_screen_coords(
                mon["left"], mon["top"], mon["width"], mon["height"]
            )
            if SETTINGS.dry_run:
                print(
                    f"    [DRY_RUN] epoch={cmd.epoch_id} {act.action} "
                    f"norm=({act.x}, {act.y}) -> screen=({sx}, {sy})"
                )
            else:
                self._mouse.position = (sx, sy)
                if act.action == "click":
                    self._mouse.click(Button.left, 1)
                elif act.action == "double_click":
                    self._mouse.click(Button.left, 2)
                elif act.action == "right_click":
                    self._mouse.click(Button.right, 1)
        elif act.action == "type" and act.text:
            if SETTINGS.dry_run:
                print(f"    [DRY_RUN] epoch={cmd.epoch_id} type {act.text!r}")
            else:
                self._keyboard.type(act.text)
        elif act.action == "scroll" and act.dy is not None:
            safe_dy = max(-MAX_SCROLL_STEP, min(MAX_SCROLL_STEP, act.dy))
            if safe_dy != act.dy:
                print(f"    [CLAMP] epoch={cmd.epoch_id} scroll dy={act.dy} -> {safe_dy}")
            if SETTINGS.dry_run:
                print(f"    [DRY_RUN] epoch={cmd.epoch_id} scroll dy={safe_dy}")
            else:
                self._mouse.scroll(0, safe_dy)
        else:
            print(f"    [DRY_RUN={SETTINGS.dry_run}] epoch={cmd.epoch_id} {act.model_dump(exclude_none=True)}")

    def _patch_mae(
        self,
        old_bgr: np.ndarray,
        new_bgr: np.ndarray,
        norm_x: float,
        norm_y: float,
        patch_size: int,
    ) -> float:
        """Compute Mean Absolute Error on a patch_size x patch_size square around (norm_x, norm_y)."""
        h, w = old_bgr.shape[:2]
        cx = round((norm_x / 1000.0) * (w - 1))
        cy = round((norm_y / 1000.0) * (h - 1))
        half = patch_size // 2

        x0 = max(0, min(w - patch_size, cx - half))
        y0 = max(0, min(h - patch_size, cy - half))
        x1 = min(w, x0 + patch_size)
        y1 = min(h, y0 + patch_size)

        old_patch = cv2.cvtColor(old_bgr[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
        new_patch = cv2.cvtColor(new_bgr[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
        return float(np.mean(cv2.absdiff(old_patch, new_patch)))