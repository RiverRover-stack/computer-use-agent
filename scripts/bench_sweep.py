import asyncio
import base64
import os
import statistics
import time

import cv2
import mss
import numpy as np
from dotenv import load_dotenv
from openai import AsyncOpenAI

load_dotenv()

BASE_URL = os.getenv("VLM_BASE_URL", "http://192.168.1.8:8080/v1")
MODEL = os.getenv("VLM_MODEL", "mlx-community/Qwen3-VL-4B-Instruct-4bit")

RESOLUTIONS = [
    (1024, 576),
    (768, 432),
    (640, 360),
]
JPEG_QUALITY = 70
RUNS_PER_RES = 3


def capture_jpeg_b64(
    sct: mss.MSS, monitor: dict, width: int, height: int
) -> tuple[str, float, int]:
    t0 = time.perf_counter()
    raw = sct.grab(monitor)
    # raw is BGRA uint8; cv2.cvtColor strips alpha, then resize + JPEG encode in C++
    frame_bgra = np.asarray(raw)
    frame_bgr = cv2.cvtColor(frame_bgra, cv2.COLOR_BGRA2BGR)
    resized = cv2.resize(frame_bgr, (width, height), interpolation=cv2.INTER_LINEAR)
    ok, buf = cv2.imencode(".jpg", resized, [int(cv2.IMWRITE_JPEG_QUALITY), JPEG_QUALITY])
    if not ok:
        raise RuntimeError("cv2.imencode failed")
    data = buf.tobytes()
    elapsed_ms = (time.perf_counter() - t0) * 1000
    return base64.b64encode(data).decode("ascii"), elapsed_ms, len(data)


async def run_once(
    client: AsyncOpenAI, sct: mss.MSS, monitor: dict, width: int, height: int
) -> tuple[float, float, float, int, str]:
    b64_img, cap_ms, size_bytes = capture_jpeg_b64(sct, monitor, width, height)
    prompt = (
        'Output exactly one NDJSON action line with no extra text. '
        f'Example: {{"action":"click","x":{width // 2},"y":{height // 2}}}. '
        'User intent: click the center of the screen.'
    )

    t_start = time.perf_counter()
    ttft_ms = None
    chunks = []

    stream = await client.chat.completions.create(
        model=MODEL,
        stream=True,
        max_tokens=40,
        temperature=0.0,
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"},
                    },
                ],
            }
        ],
    )

    async for chunk in stream:
        delta = chunk.choices[0].delta.content if chunk.choices else None
        if delta:
            if ttft_ms is None:
                ttft_ms = (time.perf_counter() - t_start) * 1000
            chunks.append(delta)

    vlm_total_ms = (time.perf_counter() - t_start) * 1000
    out = "".join(chunks).strip().replace("\n", "\\n")
    return cap_ms, (ttft_ms or vlm_total_ms), vlm_total_ms, size_bytes, out


async def main() -> None:
    client = AsyncOpenAI(base_url=BASE_URL, api_key=os.getenv("VLM_API_KEY", "not-needed"))
    try:
        with mss.MSS() as sct:
            monitor = sct.monitors[1]
            print("Warming up (1 call, excluded from averages)...")
            await run_once(client, sct, monitor, 1024, 576)

            for w, h in RESOLUTIONS:
                caps, ttfts, totals, sizes = [], [], [], []
                print(f"\n--- {w}x{h} (JPEG q={JPEG_QUALITY}) ---")
                for i in range(1, RUNS_PER_RES + 1):
                    cap_ms, ttft_ms, total_ms, size_b, out = await run_once(
                        client, sct, monitor, w, h
                    )
                    caps.append(cap_ms)
                    ttfts.append(ttft_ms)
                    totals.append(total_ms)
                    sizes.append(size_b / 1024)
                    print(
                        f"  [Run {i}] cap+jpg={cap_ms:.1f}ms ({size_b/1024:.1f}KB) | "
                        f"TTFT={ttft_ms:.1f}ms | VLM_total={total_ms:.1f}ms | out={out}"
                    )
                print(
                    f"  AVG     cap+jpg={statistics.mean(caps):.1f}ms ({statistics.mean(sizes):.1f}KB) | "
                    f"TTFT={statistics.mean(ttfts):.1f}ms | VLM_total={statistics.mean(totals):.1f}ms"
                )
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())