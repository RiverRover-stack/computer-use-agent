from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from urllib.parse import urlencode

import sounddevice as sd
import websockets

from cua.config import SETTINGS
from cua.state import IntentSnapshot, IntentState

CHUNK_SAMPLES = 640  # 40 ms per chunk at 16 kHz


class DeepgramListener:
    """Low-latency streaming STT loop over Deepgram's v1 WebSocket API."""

    def __init__(
        self,
        intent_state: IntentState,
        on_event: Callable[[IntentSnapshot], None] | None = None,
    ) -> None:
        self.intent_state = intent_state
        self.on_event = on_event
        self.dropped_audio_chunks = 0

    def _build_url(self) -> str:
        params = {
            "model": SETTINGS.deepgram_model,
            "language": SETTINGS.dg_language,
            "encoding": "linear16",
            "sample_rate": str(SETTINGS.dg_sample_rate),
            "channels": "1",
            "interim_results": "true",
            "punctuate": "true",
            "smart_format": str(SETTINGS.dg_smart_format).lower(),
            "numerals": str(SETTINGS.dg_numerals).lower(),
            "no_delay": str(SETTINGS.dg_no_delay).lower(),
            "vad_events": "true",
            "endpointing": str(SETTINGS.dg_endpointing_ms),
            "utterance_end_ms": "1000",
        }
        return f"wss://api.deepgram.com/v1/listen?{urlencode(params)}"

    async def run(self, stop_event: asyncio.Event) -> None:
        if not SETTINGS.deepgram_api_key or SETTINGS.deepgram_api_key.startswith("your_"):
            raise RuntimeError("Set a real DEEPGRAM_API_KEY in your .env file first.")

        loop = asyncio.get_running_loop()
        audio_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=50)

        def _enqueue(chunk: bytes) -> None:
            try:
                audio_queue.put_nowait(chunk)
            except asyncio.QueueFull:
                self.dropped_audio_chunks += 1

        def _audio_cb(indata, frames, time_info, status) -> None:
            if not stop_event.is_set():
                loop.call_soon_threadsafe(_enqueue, bytes(indata))

        url = self._build_url()
        headers = {"Authorization": f"Token {SETTINGS.deepgram_api_key}"}

        stream = sd.RawInputStream(
            samplerate=SETTINGS.dg_sample_rate,
            blocksize=CHUNK_SAMPLES,
            channels=1,
            dtype="int16",
            callback=_audio_cb,
        )

        # Requires websockets>=14 (installed via `uv add websockets`)
        async with websockets.connect(url, additional_headers=headers) as ws:
            with stream:
                send_task = asyncio.create_task(self._send_loop(ws, audio_queue, stop_event))
                recv_task = asyncio.create_task(self._recv_loop(ws, stop_event))
                try:
                    await stop_event.wait()
                    await ws.send(json.dumps({"type": "CloseStream"}))
                finally:
                    send_task.cancel()
                    recv_task.cancel()
                    await asyncio.gather(send_task, recv_task, return_exceptions=True)

    async def _send_loop(
        self,
        ws,
        audio_queue: asyncio.Queue[bytes],
        stop_event: asyncio.Event,
    ) -> None:
        while not stop_event.is_set():
            chunk = await audio_queue.get()
            await ws.send(chunk)

    async def _recv_loop(self, ws, stop_event: asyncio.Event) -> None:
        final_parts: list[str] = []
        last_interim_at: float | None = None
        last_interim_text: str = ""
        last_emitted_key: tuple[int, str, bool, bool] | None = None

        def _emit(
            text: str,
            is_final: bool,
            speech_final: bool,
            tail_ms: float = 0.0,
            source: str = "",
        ) -> None:
            nonlocal last_emitted_key
            key = (self.intent_state.epoch_id, text, is_final, speech_final)
            if not speech_final and key == last_emitted_key:
                return
            last_emitted_key = key
            snap = self.intent_state.update_transcript(
                text,
                is_final=is_final,
                speech_final=speech_final,
                stt_tail_ms=tail_ms,
                trigger_source=source,
            )
            if self.on_event:
                self.on_event(snap)

        async for raw_msg in ws:
            if stop_event.is_set():
                break
            msg = json.loads(raw_msg)
            msg_type = msg.get("type")

            if msg_type == "SpeechStarted":
                # Raw VAD fires on keyboard clicks/room noise; defer epoch bump
                # and barge-in to update_transcript() when real words arrive.
                continue

            if msg_type == "UtteranceEnd":
                if final_parts:
                    full_text = " ".join(final_parts).strip()
                    tail_ms = (
                        (time.perf_counter() - last_interim_at) * 1000.0
                        if last_interim_at is not None
                        else 0.0
                    )
                    final_parts.clear()
                    last_interim_at = None
                    last_interim_text = ""
                    last_emitted_key = None
                    _emit(full_text, True, True, tail_ms, source="utterance_end")
                continue

            if msg_type != "Results":
                continue

            alts = msg.get("channel", {}).get("alternatives", [])
            transcript = alts[0].get("transcript", "").strip() if alts else ""
            is_final = bool(msg.get("is_final"))
            speech_final = bool(msg.get("speech_final"))

            if transcript:
                if is_final:
                    final_parts.append(transcript)
                elif transcript != last_interim_text:
                    # Only update tail timer when actual new interim text arrives
                    last_interim_text = transcript
                    last_interim_at = time.perf_counter()

            combined = " ".join(final_parts + ([transcript] if transcript and not is_final else [])).strip()
            if speech_final:
                tail_ms = (
                    (time.perf_counter() - last_interim_at) * 1000.0
                    if last_interim_at is not None
                    else 0.0
                )
                final_parts.clear()
                last_interim_at = None
                last_interim_text = ""
                last_emitted_key = None
                if not combined:
                    continue
                _emit(combined, True, True, tail_ms, source="speech_final")
            elif combined:
                _emit(combined, is_final=is_final, speech_final=False)