# Experiment & Design Decision Log

## exp_000 — Initial TTFT Probe (`1024x576`, `PIL` + fresh `mss` handle)
- **Hypothesis:** Measure raw local prefill floor on `Qwen3-VL-4B-Instruct-4bit` over LAN (Windows -> Mac `mlx_vlm.server`).
- **Result:** Cold Run 1 TTFT = `4080.4 ms`; steady-state TTFT = `818–1012 ms`, `VLM_total` = `1168–1180 ms`, `cap+jpeg` = `131–180 ms`.
- **Takeaway:** Always warm up before benchmarking; `1024x576` leaves almost no headroom for `<1s` end-to-end.

## exp_001 — Resolution & Capture Sweep (`cv2` + reused `mss` handle)
- **Hypothesis:** Reusing `mss` + switching to `cv2` cuts capture overhead; lowering resolution cuts visual token prefill TTFT.
- **Results (avg across 3 runs, JPEG q=70):**
  - `1024x576`: `cap+jpg=85.4ms` | `TTFT=843.5ms` | `VLM_total=1179.4ms`
  - `768x432`: `cap+jpg=74.3ms` | `TTFT=606.4ms` | `VLM_total=946.2ms` (steady-state `850–880ms`)
  - `640x360`: `cap+jpg=92.9ms` | `TTFT=528.1ms` | `VLM_total=849.5ms` (steady-state `727–737ms`)
- **Hidden Quirk Caught:** Model reverted to native normalized `[0, 1000]` coordinates (`(499,499)` / `(500,500)`) when not copying the pixel example.
- **Decision:** Standardize prompt + `execute()` scaling on normalized `[0, 1000]` coordinates regardless of capture resolution.