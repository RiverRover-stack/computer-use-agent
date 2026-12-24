from __future__ import annotations

import asyncio
import base64
import json
import time

import cv2
import mss
import numpy as np
from openai import AsyncOpenAI
from pynput.mouse import Button
from pynput.mouse import Controller as MouseController

from cua.benchmark.logger import ExperimentLogger
from cua.config import SETTINGS
from cua.types import Action

SYSTEM_PROMPT = (
    "You are a fast GUI computer-use agent. "
    "Respond with EXACTLY ONE NDJSON action object per line and no extra text. "
    "Coordinates MUST be normalized integers from 0 to 1000 (0,0 = top-left; 1000,1000 = bottom-right). "
    "Scroll dy is mouse wheel steps from -10 to 10: NEGATIVE scrolls DOWN (e.g. -3), POSITIVE scrolls UP (e.g. 3). "
    "NEVER use 0-1000 values for dy. "
    "If the utterance is ambiguous, conversational, a question, or not a clear single GUI action, output noop. "
    "Valid examples:\n"
    '{"action":"click","x":500,"y":500}\n'
    '{"action":"type","text":"hello"}\n'
    '{"action":"scroll","dy":-3}\n'
    '{"action":"noop"}'
)


def capture_and_encode(sct: mss.MSS, monitor: dict) -> tuple[str, float, float, float]:
    t0 = time.perf_counter()
    raw = sct.grab(monitor)
    frame_bgra = np.asarray(raw)
    t1 = time.perf_counter()

    frame_bgr = cv2.cvtColor(frame_bgra, cv2.COLOR_BGRA2BGR)
    resized = cv2.resize(
        frame_bgr,
        (SETTINGS.capture_width, SETTINGS.capture_height),
        interpolation=cv2.INTER_LINEAR,
    )
    ok, buf = cv2.imencode(
        ".jpg", resized, [int(cv2.IMWRITE_JPEG_QUALITY), SETTINGS.jpeg_quality]
    )
    if not ok:
        raise RuntimeError("cv2.imencode failed")
    data = buf.tobytes()
    b64 = base64.b64encode(data).decode("ascii")
    t2 = time.perf_counter()

    return b64, (t1 - t0) * 1000, (t2 - t1) * 1000, len(data) / 1024


def execute_action(action: Action, monitor: dict, mouse: MouseController) -> float:
    t0 = time.perf_counter()
    if action.action in ("click", "double_click", "right_click"):
        sx, sy = action.to_screen_coords(
            monitor["left"], monitor["top"], monitor["width"], monitor["height"]
        )
        if SETTINGS.dry_run:
            print(f"    [DRY_RUN] {action.action} norm=({action.x}, {action.y}) -> screen=({sx}, {sy})")
        else:
            mouse.position = (sx, sy)
            if action.action == "click":
                mouse.click(Button.left, 1)
            elif action.action == "double_click":
                mouse.click(Button.left, 2)
            elif action.action == "right_click":
                mouse.click(Button.right, 1)
    else:
        print(f"    [DRY_RUN={SETTINGS.dry_run}] {action.model_dump()}")
    return (time.perf_counter() - t0) * 1000


async def run_trial(
    client: AsyncOpenAI,
    sct: mss.MSS,
    monitor: dict,
    mouse: MouseController,
    intent: str,
) -> dict:
    t_total_start = time.perf_counter()

    # 1. Blocking capture + encode
    b64_img, t_capture_ms, t_encode_ms, payload_kb = capture_and_encode(sct, monitor)

    # 2. Blocking inference (wait for full response, like a traditional sequential agent)
    t_infer_start = time.perf_counter()
    ttft_ms = None
    chunks: list[str] = []

    stream = await client.chat.completions.create(
        model=SETTINGS.vlm_model,
        stream=True,
        max_tokens=48,
        temperature=0.0,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": f"User intent: {intent}"},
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
            if ttft_ms is None:
                ttft_ms = (time.perf_counter() - t_infer_start) * 1000
            chunks.append(delta)

    raw_output = "".join(chunks).strip()
    t_first_cmd_ms = (time.perf_counter() - t_infer_start) * 1000

    # 3. Parse & execute
    first_line = raw_output.splitlines()[0].strip() if raw_output else ""
    try:
        action = Action.model_validate(json.loads(first_line))
        t_exec_ms = execute_action(action, monitor, mouse)
        parse_ok = True
    except Exception as exc:
        print(f"    [PARSE_ERR] {exc} | raw={raw_output!r}")
        t_exec_ms = 0.0
        parse_ok = False

    t_total_ms = (time.perf_counter() - t_total_start) * 1000
    return {
        "intent": intent,
        "t_capture_ms": round(t_capture_ms, 1),
        "t_encode_ms": round(t_encode_ms, 1),
        "t_ttft_ms": round(ttft_ms or t_first_cmd_ms, 1),
        "t_first_cmd_ms": round(t_first_cmd_ms, 1),
        "t_exec_ms": round(t_exec_ms, 1),
        "t_total_ms": round(t_total_ms, 1),
        "payload_kb": round(payload_kb, 1),
        "parse_ok": parse_ok,
        "stale_aborted": False,
        "raw_output": raw_output,
    }


async def main() -> None:
    intents = [
        "click the center of the screen",
        "click the top left corner menu area",
        "click the search bar",
        "click the taskbar area at the bottom",
        "click the close button at the top right corner",
    ]

    client = AsyncOpenAI(base_url=SETTINGS.vlm_base_url, api_key=SETTINGS.vlm_api_key)
    mouse = MouseController()
    exp = ExperimentLogger(
        name="phase1_baseline_768x432",
        config={
            "arch": "sequential",
            "model": SETTINGS.vlm_model,
            "resolution": f"{SETTINGS.capture_width}x{SETTINGS.capture_height}",
            "jpeg_q": SETTINGS.jpeg_quality,
            "dry_run": SETTINGS.dry_run,
        },
        notes="Sequential blocking baseline with normalized [0, 1000] coordinates.",
    )

    try:
        with mss.mss() as sct:
            monitor = sct.monitors[1]
            print(f"Monitor: {monitor}")
            print("Warming up (1 call, excluded from logged metrics)...")
            await run_trial(client, sct, monitor, mouse, "click the center of the screen")

            print("\nRunning 5 sequential baseline trials...")
            for idx, intent in enumerate(intents, start=1):
                metrics = await run_trial(client, sct, monitor, mouse, intent)
                exp.log_trial(metrics)
                print(
                    f"[{idx}/5] cap={metrics['t_capture_ms']}ms | enc={metrics['t_encode_ms']}ms | "
                    f"TTFT={metrics['t_ttft_ms']}ms | 1st_cmd={metrics['t_first_cmd_ms']}ms | "
                    f"total={metrics['t_total_ms']}ms | ok={metrics['parse_ok']}"
                )
    finally:
        await client.close()

    summary = exp.finalize()
    print(f"\nSaved run to: {exp.run_dir}")
    print(f"Total P50: {summary['metrics']['t_total_ms']['p50']} ms | P95: {summary['metrics']['t_total_ms']['p95']} ms")


if __name__ == "__main__":
    asyncio.run(main())