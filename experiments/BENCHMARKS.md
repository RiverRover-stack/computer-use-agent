# Performance Benchmarks

Every architectural change in this project was backed by a logged benchmark inside `experiments/runs/`. Instead of just dumping a final table, this doc walks through the numbers in the order I discovered them—including the surprises where an "optimization" actually made things slower until I found the real bottleneck.

### Quick Glossary (If You're New to Latency Metrics)
* **TTFT (Time to First Token):** How long from sending the screenshot until the AI sends back its very first character. Most of this is the Mac "reading" the image (image prefill).

* **1st Cmd:** Time until the first complete JSON action line arrives.
* **Total:** End-to-end time from trigger to action execution (for voice runs, this starts right after Deepgram finishes transcribing).
* **P50 (Median) & P95:** P50 is the typical run; P95 is the slow tail (worst 5%).
* **Non-VLM Overhead:** `Total − 1st Cmd`—the time spent on *my* code (capture, encoding, parsing, safety checks) rather than waiting on the AI.

---

## Chapter 1: The Cold Start & Resolution Reality Check (Phase 0)

When I sent my very first request to `Qwen3-VL-4B-Instruct-4bit` on the Mac over Wi-Fi, **TTFT was `4,080.4 ms`** (`4,432.1 ms` total). That wasn't the real speed—it was Metal compiling GPU kernels on a cold start. Adding one unlogged `warmup()` call dropped steady-state TTFT to `818–1,012 ms`.

Still, at `1024x576`, the VLM alone took `~1.17 seconds`—already past our 1-second target. I ran a resolution sweep (`bench_sweep.py`, JPEG `q=70`) to see how much image size mattered:

| Resolution | Avg JPEG Payload | Avg TTFT (3 runs) | Avg VLM Total | Steady-State VLM (Runs 2–3) |
| :--- | :--- | :--- | :--- | :--- |
| `1024x576` | `59.5 KB` | `843.5 ms` | `1179.4 ms` | `1166.5–1168.5 ms` |
| **`768x432` (Chosen)** | **`40.1 KB`** | **`606.4 ms`** | **`946.2 ms`** | **`849.6–880.1 ms`** |
| `640x360` | `33.2 KB` | `528.1 ms` | `849.5 ms` | `727.4–737.3 ms` |

**Takeaway:** Cutting resolution to `768x432` shaved `~300 ms` off VLM time while keeping small buttons and text readable. `640x360` was another `~130 ms` faster, but tiny UI icons start getting cramped.

---

## Chapter 2: The Sequential Baseline (Phase 1)

I ran a 5-trial sequential baseline (`cua.baseline`) to set a strict reference point.
* **First catch:** My initial run hit `1,336.1 ms` P50—way slower than expected. Checking auto-generated `config.json` caught a stale `.env` that was still sending `1024x576`.

* **Clean `768x432` baseline:** Re-running with `.env` fixed dropped Total P50 by **`-374.9 ms`** (`1336.1 ms` -> `961.2 ms`), with `46.6 ms` of non-VLM overhead (`mss` grab + resize + encode).
* Later, after expanding `SYSTEM_PROMPT` with scroll and `noop` safety rules in Phase 3.1, the sequential baseline sat at **`1,025.5 ms` P50** (`P95: 1,037.3 ms`, `Non-VLM: 47.5 ms`).

---

## Chapter 3: The Plot Twist — When Concurrent Was Slower (Phase 2 & 3.1)

Moving screen capture into a background thread (`ScreenObserver`) worked great on paper: **non-VLM overhead fell by 96%**, from `47.5 ms` down to **`1.9 ms`** (`enc=0.9–1.0 ms`).

Yet when I ran Phase 1 and Phase 2 **back-to-back 43 seconds apart**, the concurrent agent actually *lost* on Total P50:
* **Phase 1 (Sequential):** `TTFT P50 = 607.6 ms` (spread `22.9 ms`) | `Total P50 = 1,025.5 ms`

* **Phase 2 (Concurrent, `mss` @ 26 FPS):** `TTFT P50 = 673.9 ms` (spread `71.3 ms`) | `Total P50 = 1,033.0 ms`

**Why?** `mss.grab()` on a `2880x1620` desktop took `35.9 ms` per frame—longer than the `33.3 ms` budget for 30 FPS. That meant the observer thread ran at **100% duty cycle with zero sleep**, fighting `asyncio` for Windows CPU and memory bandwidth while uploading JPEGs and streaming tokens.

---

## Chapter 4: Solving Contention & Upgrading to `dxcam` (Phase 3.2 & 3.4)

To prove it was CPU contention, I changed just one number: capped `TARGET_FPS=13` (`~50%` duty cycle, giving the thread `~39 ms` of sleep between frames).
* **Result (`mss` @ 12.9 FPS):** `TTFT P50` dropped by **`-43.5 ms`** (`673.9` -> `630.4 ms`), jitter collapsed by 67% (`71.3` -> `23.7 ms`), and **Total P50 beat Phase 1 at `993.1 ms`**.

Next, I swapped `mss` for **`dxcam` (DirectX Desktop Duplication)** at `TARGET_FPS=30` to see if I could get full 30 FPS *without* the CPU tax.

* **Result (`dxcam` @ 30.0 FPS):** `avg_grab_ms` plunged from `37.0 ms` down to **`1.0 ms`** idle (`5.0–6.5 ms` active), `avg_diff_ms` hit `0.05 ms`, and Total P50 hit our best score yet: **`971.5 ms`** (**`-54.0 ms` vs. Phase 1**), with the tightest `TTFT` spread (`21.1 ms`) of any concurrent run.
* **Bonus catch:** The first `dxcam` run logged impossible `frame_age` values (`7.0 ms` and `24.2 ms`) due to in-place timestamp mutation on idle frames. Switching to immutable `dataclasses.replace()` fixed `frame_age` to a physically accurate `967.0–1,050.8 ms` (`total + 15.8–32.3 ms`).

---

## Chapter 5: Live Voice, Streaming & Safety Guards (Phase 3.3)

Benchmarks on static text prompts only tell half the story. In live voice testing (`20261225_134936_phase2_voice_768x432`, 11 spoken epochs):
* **NDJSON streaming saved real time:** On multi-step commands, line 1 executed **`~344 ms` earlier** than line 2 (`955.6 ms` vs `1,299.8 ms`).

* **`64x64` Visual Staleness Guard worked with zero measurable cost:**
  * Static targets passed cleanly at **`mae = 0.0–9.04`**.
  * Shifted targets (scrolling / Alt+Tab right after speaking) were caught cleanly at **`mae = 24.14–26.90`** (`3/3` aborted via `visual_shift`).
  * Non-VLM overhead stayed at **`1.6–2.4 ms`** even with the patch check running.
* **Safety stats:** `0` parse errors, `0` blank `FINAL:` packets, `2/2` real spoken barge-ins cancelled cleanly, and `5/5` stale multi-line follow-ups caught by `ttl_exceeded`.
* **Honest voice latency limit:** `t_total_ms` starts *after* Deepgram emits `FINAL`. Including Deepgram's endpointing wait (`stt_tail`: `249–688 ms` on `speech_final`, `1,544–2,849 ms` on `utterance_end`), real end-of-speech-to-click is typically **`~1.5s–2.5s`**. Afternoon runs also saw Mac-side `TTFT` plateau around `~835 ms` (likely thermal/power state), making `caffeinate -dimsu` and wall power important for live demos.

---

## Master Benchmark Progression (`768x432`, `Qwen3-VL-4B-Instruct-4bit`)

| Stage / Run | Arch & Backend | FPS | Avg Grab | TTFT P50 (Spread) | 1st Cmd P50 | Total P50 | Total P95 | Non-VLM |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Ph 1 (1024x576*)** | Sequential / `mss` | — | ~45 ms | 895.5 ms | 1238.7 ms | 1336.1 ms | 1356.4 ms | 97.4 ms |
| **Ph 1 (Early 768)** | Sequential / `mss` | — | 36–42 ms | 556.2 ms (8.5) | 914.6 ms | 961.2 ms | 966.5 ms | 46.6 ms |
| **Ph 3.1 (Baseline)** | Sequential / `mss` | — | 40–54 ms | 607.6 ms (22.9) | 978.0 ms | 1025.5 ms | 1037.3 ms | 47.5 ms |
| **Ph 3.1 (Contention)** | 4-Loop / `mss` | 26.0 | 35.9 ms | 673.9 ms (71.3) | 1031.1 ms | 1033.0 ms | 1083.0 ms | 1.9 ms |
| **Ph 3.2 (FPS Cap)** | 4-Loop / `mss` | 12.9 | 37.0 ms | 630.4 ms (23.7) | 991.6 ms | 993.1 ms | 1018.3 ms | 1.5 ms |
| **Ph 3.4 (Final)** | **4-Loop / `dxcam`** | **30.0** | **1.0 ms** | **634.2 ms (21.1)** | **967.2 ms** | **971.5 ms** | **1018.9 ms** | **4.3 ms** |
| **Ph 3.3 (Live Voice†)** | 4-Loop / `mss` | 13.0 | 37.9 ms | 834.5 ms (27.0) | 1213.2 ms | 1215.3 ms† | 1300.0 ms† | 1.9 ms |

*\*Caught via `config.json` (.env mismatch).*  
*†Live voice shows 1st-command latency (`is_first_cmd=True`, `n=9`); excludes Deepgram `stt_tail` (`249–1,587 ms`).*