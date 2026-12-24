import asyncio
import base64
import io
import os
import time

import mss
from dotenv import load_dotenv
from openai import AsyncOpenAI
from PIL import Image

load_dotenv()

BASE_URL = os.getenv("VLM_BASE_URL", "http://192.168.1.8:8080/v1")
MODEL = os.getenv("VLM_MODEL", "mlx-community/Qwen3-VL-4B-Instruct-4bit")
WIDTH = int(os.getenv("CAPTURE_WIDTH", "1024"))
HEIGHT = int(os.getenv("CAPTURE_HEIGHT", "576"))


def capture_jpeg_b64() -> tuple[str, float, int]:
    t0 = time.perf_counter()
    with mss.MSS() as sct:
        raw = sct.grab(sct.monitors[1])
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    img = img.resize((WIDTH, HEIGHT), Image.Resampling.BILINEAR)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=70)
    data = buf.getvalue()
    elapsed_ms = (time.perf_counter() - t0) * 1000
    return base64.b64encode(data).decode("ascii"), elapsed_ms, len(data)


async def run_once(client: AsyncOpenAI, run_idx: int) -> None:
    b64_img, cap_ms, size_bytes = capture_jpeg_b64()
    prompt = (
        'Output exactly one NDJSON action line with no extra text. '
        'Example: {"action":"click","x":512,"y":288}. '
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

    total_vlm_ms = (time.perf_counter() - t_start) * 1000
    output = "".join(chunks).strip().replace("\n", "\\n")
    print(
        f"[Run {run_idx}] capture+jpeg={cap_ms:.1f}ms ({size_bytes/1024:.1f}KB) | "
        f"TTFT={ttft_ms:.1f}ms | VLM_total={total_vlm_ms:.1f}ms | out={output}"
    )


async def main() -> None:
    client = AsyncOpenAI(base_url=BASE_URL, api_key=os.getenv("VLM_API_KEY", "not-needed"))
    try:
        # Run 1 warms up the HTTP connection and KV/model caches; Runs 2-4 show steady-state
        for i in range(1, 5):
            await run_once(client, i)
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())