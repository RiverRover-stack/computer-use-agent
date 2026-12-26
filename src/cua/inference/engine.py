from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx
import numpy as np
from openai import AsyncOpenAI

from cua.baseline import SYSTEM_PROMPT
from cua.config import SETTINGS
from cua.perception.uia import LatestUIContext
from cua.state import IntentSnapshot, IntentState, LatestFrameSlot
from cua.types import Action


def check_vlm_ready(base_url: str, timeout_s: float = 2.0) -> None:
    """Fail fast before logging an experiment if the LAN Mac server is unreachable."""
    try:
        r = httpx.get(f"{base_url.rstrip('/')}/models", timeout=timeout_s)
        r.raise_for_status()
    except Exception as exc:
        raise SystemExit(
            f"[ABORT] Cannot reach VLM server at {base_url} ({exc}). "
            "Check Mac server, caffeinate, and Wi-Fi."
        )


@dataclass
class ActionCommand:
    epoch_id: int
    intent_text: str
    action: Action
    frame_id: int
    frame_captured_at: float
    intent_ready_at: float
    t_encode_ms: float
    t_stt_ms: float | None
    t_ttft_ms: float
    t_first_cmd_ms: float
    payload_kb: float
    raw_line: str
    is_first_cmd: bool
    frame_bgr: np.ndarray | None = None


class NDJSONStreamParser:
    """Extracts complete lines as tokens stream in, without waiting for EOF."""

    def __init__(self) -> None:
        self._buf: str = ""

    def feed(self, chunk: str) -> list[str]:
        self._buf += chunk
        lines: list[str] = []
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            cleaned = line.strip()
            if cleaned and not cleaned.startswith("```"):
                lines.append(cleaned)
        return lines

    def flush(self) -> list[str]:
        cleaned = self._buf.strip()
        self._buf = ""
        if cleaned and not cleaned.startswith("```"):
            return [cleaned]
        return []


def _clean_and_repair_json(raw_line: str) -> str | None:
    """Extract JSON object from a streamed line and repair common Qwen3-VL-4B syntax drift."""
    line = raw_line.strip()
    if not line or line.startswith("```"):
        return None

    start = line.find("{")
    end = line.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    line = line[start : end + 1]

    # Fix tuple drift: {"action":"click","x":376, 288} -> {"action":"click","x":376,"y":288}
    line = re.sub(
        r'("x"\s*:\s*-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*([,}])',
        r'\1,"y":\2\3',
        line,
    )
    # Fix stray quote after numeric x/y: "x":225","y":122 -> "x":225,"y":122
    line = re.sub(
        r'("(?:x|y|dy|dx)"\s*:\s*-?\d+(?:\.\d+)?)"(\s*[,}])',
        r"\1\2",
        line,
    )
    return line


class InferenceEngine:
    """Event-gated VLM inference loop with persistent HTTP client and barge-in cancel."""

    def __init__(
        self,
        frame_slot: LatestFrameSlot,
        intent_state: IntentState,
        actions_queue: asyncio.Queue[ActionCommand],
        on_parse_error: Callable[[IntentSnapshot, str, float, float, float], None] | None = None,
        ui_context: LatestUIContext | None = None,
    ) -> None:
        self.frame_slot = frame_slot
        self.intent_state = intent_state
        self.actions_queue = actions_queue
        self.on_parse_error = on_parse_error
        self.ui_context = ui_context

        self.mode = SETTINGS.vlm_mode.lower()
        self._client: AsyncOpenAI | None = None
        if self.mode != "mock":
            self._client = AsyncOpenAI(
                base_url=SETTINGS.vlm_base_url,
                api_key=SETTINGS.vlm_api_key,
                max_retries=1,
                timeout=10.0,
            )

        self.inferences_started = 0
        self.inferences_cancelled = 0
        self.parse_errors = 0
        self._last_inferred_epoch = -1

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()

    async def warmup(self) -> None:
        """One unlogged warmup call to pay Metal/connection cold-start upfront."""
        frame = self.frame_slot.get_latest(mark_consumed=False)
        if frame is None or self.mode == "mock":
            return
        fake_intent = IntentSnapshot(
            epoch_id=-1,
            text="click the center of the screen",
            is_final=True,
            speech_final=True,
            updated_at=time.perf_counter(),
        )
        await self._infer_once(fake_intent, emit_actions=False)

    async def run(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            wait_change = asyncio.create_task(self.intent_state.on_change.wait())
            wait_stop = asyncio.create_task(stop_event.wait())
            _, pending = await asyncio.wait(
                {wait_change, wait_stop}, return_when=asyncio.FIRST_COMPLETED
            )
            for p in pending:
                p.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

            if stop_event.is_set():
                break

            self.intent_state.on_change.clear()
            intent = self.intent_state.current
            if intent is None or not intent.text:
                continue
            if intent.epoch_id <= self._last_inferred_epoch:
                continue

            self._last_inferred_epoch = intent.epoch_id
            self.intent_state.on_barge_in.clear()
            self.intent_state.inference_active = True
            self.inferences_started += 1

            infer_task = asyncio.create_task(self._infer_once(intent, emit_actions=True))
            barge_task = asyncio.create_task(self.intent_state.on_barge_in.wait())
            stop_task = asyncio.create_task(stop_event.wait())

            try:
                done, _ = await asyncio.wait(
                    {infer_task, barge_task, stop_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if barge_task in done and infer_task not in done:
                    self.inferences_cancelled += 1
                    print(f"    [BARGE_IN] Cancelled in-flight inference for epoch={intent.epoch_id}")
            finally:
                for t in (barge_task, stop_task):
                    if not t.done():
                        t.cancel()
                if not infer_task.done():
                    infer_task.cancel()
                await asyncio.gather(infer_task, barge_task, stop_task, return_exceptions=True)
                self.intent_state.on_barge_in.clear()
                self.intent_state.inference_active = False

    async def _token_stream(self, b64_img: str, intent_text: str):
        if self.mode == "mock":
            fake = '{"action":"click","x":500,"y":500}\n'
            await asyncio.sleep(0.20)
            for i in range(0, len(fake), 8):
                yield fake[i : i + 8]
                await asyncio.sleep(0.03)
            return

        assert self._client is not None
        user_text = f"User intent: {intent_text}"
        if self.ui_context is not None and SETTINGS.enable_uia:
            hint, matched = self.ui_context.format_hint(intent_text, SETTINGS.uia_max_elements)
            if hint:
                user_text = f"{hint}\n\n{user_text}"
                if matched:
                    top = ", ".join(f"{el.name}@[{el.x},{el.y}]" for el in matched[:3])
                    print(f"    [UIA_HINT] matched: {top}")

        stream = None
        try:
            stream = await self._client.chat.completions.create(
                model=SETTINGS.vlm_model,
                stream=True,
                max_tokens=48,
                temperature=0.0,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": user_text},
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"},
                            },
                        ],
                    },
                ],
            )
            async for chunk in stream:
                delta = chunk.choices[0].delta.content if chunk.choices else None
                if delta:
                    yield delta
        finally:
            if stream is not None:
                close_fn = getattr(stream, "close", None)
                if callable(close_fn):
                    with contextlib.suppress(Exception):
                        result = close_fn()
                        if inspect.isawaitable(result):
                            await result

    async def _infer_once(self, intent: IntentSnapshot, emit_actions: bool) -> None:
        frame = self.frame_slot.get_latest(mark_consumed=emit_actions)
        if frame is None:
            print("    [INFER_SKIP] No frame captured yet.")
            return

        # Lazy JPEG encode (runs only when inference actually fires)
        b64_img, enc_ms, payload_kb = frame.get_jpeg_b64(SETTINGS.jpeg_quality)

        parser = NDJSONStreamParser()
        t_start = time.perf_counter()
        ttft_ms: float | None = None
        emitted_count = 0
        raw_parts: list[str] = []

        async def _emit_line(line: str) -> None:
            nonlocal emitted_count
            if not emit_actions:
                return
            repaired = _clean_and_repair_json(line)
            if repaired is None:
                return
            t_cmd_ms = (time.perf_counter() - t_start) * 1000.0
            try:
                action = Action.model_validate(json.loads(repaired))
            except Exception as exc:
                self.parse_errors += 1
                print(f"    [PARSE_ERR] {exc} | line={line!r} | repaired={repaired!r}")
                if self.on_parse_error and emitted_count == 0:
                    self.on_parse_error(intent, line, enc_ms, ttft_ms or t_cmd_ms, t_cmd_ms)
                return

            cmd = ActionCommand(
                epoch_id=intent.epoch_id,
                intent_text=intent.text,
                action=action,
                frame_id=frame.frame_id,
                frame_captured_at=frame.captured_at,
                intent_ready_at=intent.updated_at,
                t_encode_ms=enc_ms,
                t_stt_ms=intent.stt_tail_ms,
                t_ttft_ms=ttft_ms or t_cmd_ms,
                t_first_cmd_ms=t_cmd_ms,
                payload_kb=payload_kb,
                raw_line=line,
                is_first_cmd=(emitted_count == 0),
                frame_bgr=frame.frame_bgr,
            )
            emitted_count += 1
            await self.actions_queue.put(cmd)

        async for delta in self._token_stream(b64_img, intent.text):
            if ttft_ms is None:
                ttft_ms = (time.perf_counter() - t_start) * 1000.0
            raw_parts.append(delta)
            for complete_line in parser.feed(delta):
                await _emit_line(complete_line)

        for trailing_line in parser.flush():
            await _emit_line(trailing_line)

        if emit_actions and emitted_count == 0 and self.on_parse_error:
            t_end_ms = (time.perf_counter() - t_start) * 1000.0
            self.on_parse_error(intent, "".join(raw_parts).strip(), enc_ms, ttft_ms or t_end_ms, t_end_ms)