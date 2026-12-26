# Engineering Findings Log

A running log of verified technical findings from benchmarking and live testing the 4-loop Computer-Use Agent (`Qwen3-VL-4B-Instruct-4bit` on Mac LAN + Windows `2880x1620` + Deepgram Nova-3).

## 1. Resolution Is the Largest Single Latency Lever

* **Finding:** Dropping capture resolution from `1024x576` to `768x432` cut Phase 1 Total P50 by **`-374.9 ms` (-28.1%)** (`1336.1 ms` -> `961.2 ms`) and improved small-target grounding (top-right close button moved from `(756, 544)` to `(979, 24)`).

* **Why it matters:** Image prefill (`TTFT`) is \~55–65% of total VLM latency. `640x360` is another \~`130 ms` faster (`727-737 ms` steady-state VLM), held in reserve if STT tuning isn't enough.

## 2. Decoupling `observe()` Cuts Non-VLM Overhead by \~96%

* **Finding:** In back-to-back tests (`00:08` vs `00:09`), moving `mss` capture + `cv2` resize to a background thread with lazy cached JPEG encoding dropped non-VLM critical-path overhead (`Total P50 - 1st Cmd P50`) from **`47.5 ms` to `1.9 ms`** (`enc` = `0.9-1.0 ms`).

* **Backpressure proof:** `LatestFrameSlot` (single-slot conflating buffer) kept memory flat across all runs (`overwritten`: `174/180` in bench, `1628/1635` in live voice) with zero queue buildup.

## 3. A Maxed-Out Background Capture Thread Adds `+66 ms` TTFT Contention

* **Finding:** Even when Phase 1 and Phase 2 ran 43 seconds apart on the same screen and Wi-Fi, Phase 2 `TTFT P50` was **`+66.3 ms` higher** (`673.9 ms` vs `607.6 ms`) with 3x wider spread (`71.3 ms` vs `22.9 ms`).

* **Cause:** `ScreenObserver` targeted 30 FPS (`33.3 ms` budget) while `mss.grab()` took `35.9 ms` (`26.0 FPS`), running at 100% duty cycle with zero sleep and competing for Windows CPU/memory bandwidth during HTTP I/O.

* **Implication:** Capping `TARGET_FPS` (e.g., `10 FPS`) or switching to DirectX (`dxcam`) is required to realize the full \~`45 ms` speedup from decoupling.

## 4. `mss` Performance Varies Widely Under System Load

* **Finding:** On `2880x1620`, continuous `mss.grab()` ranged from **`35.9-36.6 ms` (`25.8-26.0 FPS`)** in a clean session to **`63.9-84.6 ms` (`11.4-14.6 FPS`)** under heavier desktop/thermal load.

* **Implication:** Windows GDI screen capture is not reliable for sustained 30 FPS at high resolution; `dxcam` is the right benchmark candidate for Phase 3.

## 5. NDJSON Line-by-Line Streaming Delivers Real Head-Start Gains

* **Finding:** In Phase 3.1 live voice (`epoch=1`: *"Scroll down, and click on the master branch"*), `NDJSONStreamParser` dispatched line 1 (`scroll dy=-3`) at **`955.6 ms`**, **`344.2 ms` earlier** than line 2 (`1299.8 ms`).

* **Safety interaction:** On `epoch=2`, line 3 arrived at `1673.3 ms` (`frame_age=1717.1 ms`) and was cleanly aborted by `[STALE_DROP:ttl_exceeded]`. However, if line 1 mutates the screen (e.g., scrolls), line 2 still needs a local `64x64` pixel-patch check before clicking.

## 6. Prompt + Code Guardrails Fix Small-Model Failure Modes Fast

* **Finding:** Adding explicit scroll range/sign (`-10..10`, negative = down) + `MAX_SCROLL_STEP=10` immediately fixed `dy=500` -> `dy=-3`. Adding explicit `noop` rules immediately stopped conversational questions (`epoch=4`, `epoch=5`) from triggering random `(500, 500)` clicks (`noop` returned in `876-889 ms`).

* **Trade-off:** Longer `SYSTEM_PROMPT` added \~`20-50 ms` to baseline `TTFT` (`556 ms` -> `608 ms` alongside normal drift), which is worth it for safety before `DRY_RUN=false`.

## 7. Deepgram `speech_final` vs. `utterance_end` Dominates Real Voice Latency

* **Finding:** Tagging `trigger_source` showed `speech_final` tails typically land at **`249-688 ms`**, whereas fallback `utterance_end` waits hit **`1903 ms`** (`epoch=1`).

* **Implication:** True end-of-speech-to-action latency (`stt_tail + t_total_ms`) is currently `~1.4s-2.8s`. Pulling real voice latency under `1s` requires attacking both `DG_ENDPOINTING_MS` and VLM prefill/generation time.

## 8. Barge-In Works Upstream, Keeping Executor Stale Drops at Zero

* **Finding:** In Phase 2 live voice, `5/8` in-flight inferences were cancelled upstream via `epoch_id` barge-in before reaching `execute()` (`stale_epoch=0`).

* **Trade-off:** Because Deepgram VAD (`SpeechStarted`) fires before words are decoded, filler words (`"Okay."`, `"Yeah."`) can still trigger barge-ins even when `is_filler_utterance()` blocks them from starting new VLM calls.


## 9. Capping `TARGET_FPS=13` Beat Sequential on Total P50 (C3 Resolved)

Run `20261225_125233_phase2_concurrent_768x432` tested `TARGET_FPS=13` on `768×432` (`Qwen3-VL-4B-Instruct-4bit`, `n=5`):

| Metric | Phase 1 (`sequential`) | Phase 2 (`26.0 FPS`) | Phase 2 (`12.9 FPS`) |
|---|---|---|---|
| **TTFT P50** | `607.6 ms` | `673.9 ms` | **`630.4 ms`** |
| **TTFT Spread** | `22.9 ms` | `71.3 ms` | **`23.7 ms`** |
| **1st Cmd P50** | `978.0 ms` | `1031.1 ms` | **`991.6 ms`** |
| **Total P50 / P95** | `1025.5 / 1037.3 ms` | `1033.0 / 1083.0 ms` | **`993.1 / 1018.3 ms`** |
| **Non-VLM Overhead** | `47.5 ms` | `1.9 ms` | **`1.5 ms` (−97%)** |
| **Observer Stats** | — | `26.0 FPS`, `grab=35.9 ms` | `12.9 FPS`, `grab=37.0 ms`, `97/103` overwritten |

- Giving the `mss` thread `~39 ms` of sleep between frames cut `TTFT P50` by `43.5 ms` and collapsed jitter by `~67%` vs. `26.0 FPS`.
- `frame_age` stayed tightly grouped at `1013.3–1083.7 ms` (over `415 ms` headroom under `ACTION_TTL_MS=1500`).
- Note: Runs were taken at different times of day, so minor LAN/thermal drift is possible, though the drop in jitter matches reduced Windows CPU contention.