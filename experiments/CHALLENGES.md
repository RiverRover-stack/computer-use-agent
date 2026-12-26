# Challenges Faced & Solutions (Phase 0 to Phase 4)

A crisp log of the real technical issues hit while building the 4-loop Computer-Use Agent (`Qwen3-VL-4B-Instruct-4bit` on Mac LAN + Windows `2880x1620` + Deepgram Nova-3 + UI Automation), and how each was tackled.

**Status:** 17 Solved · 3 Partial · 2 Open

---

## Phase 0 — Getting the VLM Under 1 Second

1. **Cold-start TTFT spike (`4080.4 ms`) —**
   * **Challenge:** The first call to `mlx_vlm.server` spiked over 4s (Metal kernel compilation + HTTP setup), skewing P50/P95 metrics.

   * **Tackled:** Added one unlogged `warmup()` call before starting the clock in all benchmark and agent scripts. Steady-state TTFT settled at `818–1012 ms` (`1024x576`).

2. **`1024x576` prefill blew past the 1s budget —**
   * **Challenge:** Even warmed up, `1024x576` took `1166–1180 ms` just for VLM inference, leaving zero headroom for voice or execution.

   * **Tackled:** Ran a resolution sweep (`bench_sweep.py`, JPEG `q=70`) across `1024x576`, `768x432`, and `640x360`. Locked `768x432` to keep UI text readable while cutting Phase 1 P50 by **`-374.9 ms`** (`1336.1 ms` -> `961.2 ms`).

3. **Mixed coordinate systems (`pixels` vs. `[0, 1000]`) —**
   * **Challenge:** Passing pixel examples caused Qwen3-VL to output pixels at `1024x576` and normalized `[0, 1000]` coords at smaller resolutions.

   * **Tackled:** Locked `SYSTEM_PROMPT` and Pydantic `Action` bounds strictly to `[0, 1000]`, scaling to real monitor pixels (`2880x1620`) inside `execute()` via `to_screen_coords()`.

---

## Phase 1 — Locking Down a Clean Baseline

4. **Silent `.env` mismatch logged the wrong resolution —**
   * **Challenge:** A run named `phase1_baseline_768x432` came back at `1336.1 ms` P50 because `.env` still held `1024x576`.

   * **Tackled:** Caught it immediately via auto-generated `config.json`. Fixed `.env`, re-ran Phase 1 cleanly (`961.2 ms` P50), and kept the old run labeled honestly.

5. **Windows -> Mac LAN `APIConnectionError` —**
   * **Challenge:** `cua.baseline` crashed mid-run even though `mlx_vlm.server` was listening on `:8080` (LAN/DHCP drift or Mac sleep).

   * **Tackled:** Added a 2s `/v1/models` pre-flight check (`check_vlm_ready()`) before `ExperimentLogger` starts, set `max_retries=1, timeout=10.0`, and ran the Mac under `caffeinate -dimsu`.

6. **Slow capture & JPEG encoding on the hot path —**
   * **Challenge:** Blocking capture + PIL resize/encode took `131–180 ms` early on (and `46.6–47.5 ms` even with OpenCV in Phase 1).

   * **Tackled:** Moved capture to a background `ScreenObserver` thread, downscaled `2880x1620` BGRA before stripping alpha, and made JPEG+Base64 encoding lazy and cached. Non-VLM overhead fell from **`47.5 ms` -> `1.5–1.9 ms` (`-96%`)**.

---

## Phase 2 — Going Concurrent & Adding Live Voice

7. **`uv add websockets` editable build error —**
   * **Challenge:** `uv_build` failed after renaming the package folder to `src\cua\` because `pyproject.toml` still pointed to the old name and `__init__.py` was missing.

   * **Tackled:** Set `module-name = "cua"` under `[tool.uv.build-backend]` in `pyproject.toml` and added `src\cua\__init__.py`.

8. **`Ctrl+C` exit traceback & uncommitted Git hashes —**
   * **Challenge:** `Ctrl+C` dumped noisy `asyncio` `CancelledError` tracebacks on Windows, and `COMPARISON.md` logged `uncommitted` for every run.

   * **Tackled:** Added a `Ctrl+Shift+K` global kill switch + caught `KeyboardInterrupt` in `agent.py`, and committed phase checkpoints so runs log real Git hashes.

9. **Unsafe `scroll dy=500` output (wrong scale & sign) —**
   * **Challenge:** On live voice `epoch=6` (*"go downwards..."*), Qwen3-VL emitted `scroll dy=500`—reusing the `[0, 1000]` scale and scrolling *up* in `pynput`.

   * **Tackled:** Caught safely by `DRY_RUN=True`. Clamped `dy` to `[-10, 10]` in `executor.py` and added explicit scroll sign/range rules to `SYSTEM_PROMPT`. Verified live (`epoch=1` emitted `dy=-3`).

---

## Phase 3 — Contention, `dxcam`, Barge-In & Shifting UI

10. **`TTFT` creep & jitter in concurrent mode —**
    * **Challenge:** At `26.0 FPS`, Phase 2 (`1033.0 ms` P50) actually trailed Phase 1 (`1025.5 ms` P50) in a back-to-back test because `mss` ran at 100% duty cycle with zero sleep, competing for Windows CPU during HTTP streaming.

    * **Tackled:** First capped `TARGET_FPS=13` (~50% duty), cutting `TTFT P50` by **`-43.5 ms`** (`673.9` -> `630.4 ms`), collapsing spread by 67% (`71.3` -> `23.7 ms`), and beating Phase 1 (`993.1 ms` P50). Then swapped to `dxcam` for full 30 FPS without contention.

11. **`mss` couldn't hold 30 FPS on `2880x1620` —**
    * **Challenge:** Windows GDI `mss.grab()` took `35.9–37.9 ms` cool (`~26 FPS` max) and `63.9–84.6 ms` under load (`11–14 FPS`).

    * **Tackled:** Added `CAPTURE_BACKEND=dxcam` (DirectX Desktop Duplication). Hit **`30.0 FPS`** exact with **`1.0 ms`** avg grab (`5.0–6.5 ms` active) and our best benchmark: **`971.5 ms` Total P50** (`-54.0 ms` vs. Phase 1).

12. **In-place timestamp mutation broke `frame_age` on `dxcam` —**
    * **Challenge:** First `dxcam` run logged impossible `frame_age` values (`7.0 ms`, `24.2 ms`) after a `~1000 ms` VLM call because idle-frame refreshes mutated `last_snap.captured_at` in place while `infer()` held the same object.

    * **Tackled:** Switched to immutable `dataclasses.replace(last_snap, captured_at=t0)` + `LatestFrameSlot.refresh_latest()`. Re-run verified accurate `frame_age` (`total + 15.8–32.3 ms`).

13. **Noise-triggered false barge-ins & blank `FINAL:` spam —**
    * **Challenge:** Live voice run `13:35` printed `13` empty `FINAL:` lines and fired `3` false `[BARGE_IN]` cancellations on keyboard/mouse clicks because raw Deepgram VAD (`SpeechStarted`) fired before words existed.

    * **Tackled:** Gated barge-in on actual non-empty spoken transcripts (with filler filtering) and dropped empty `speech_final` packets. Re-test (`13:49`) hit `0` blank lines, `0` false barge-ins, and `2/2` real spoken barge-ins.

14. **Shifting UI elements & tight `frame_age` headroom — `PARTIAL (Visual Guard Solved)`**
    * **Challenge:** `epoch_id` and `ACTION_TTL_MS=1500` alone couldn't catch a popup or post-scroll shift right under a click target.

    * **Tackled:** Added a `64x64` local pixel-patch MAE guard (`PATCH_MAE_THRESHOLD=12.0`) in `executor.py`. Live voice (`13:49`) passed static targets (`mae=0.0–9.04`) and aborted shifted targets (`mae=24.14–26.90`, `3/3` caught via `visual_shift`) with zero measurable overhead (`1.6–2.4 ms` non-VLM). Global `DIFF_THRESHOLD=2.0` remains coarse for tiny background diffs, but click safety is covered.

15. **4B model grounding & occasional JSON syntax slips —**
    * **Challenge:** Early runs clicked `(500, 500)` on casual questions, and one messy transcript (`13:35`, `epoch=2`) dropped a JSON key (`{"action":"click","x":378, 912}`).

    * **Tackled:** Explicit `noop` rules fixed casual questions (`epoch=4, 5` returned `noop` in `876–889 ms`). Wired `_clean_and_repair_json()` into `_emit_line()` in `src/cua/inference/engine.py` to fix tuple drift (`{"action":"click","x":378, 912}` -> `"y":912`), strip stray numeric quotes, and drop non-JSON chatter/fences before Pydantic validation. Complex multi-step commands remain a 4B model limit.

16. **Real end-to-end voice latency is over 1s —**
    * **Challenge:** `t_total_ms` starts *after* Deepgram emits `FINAL`. Including `stt_tail` (`249–688 ms` on `speech_final`, `1544–2849 ms` on `utterance_end`) puts real speech-to-click at `~1.5s–2.8s`.

    * **Next step:** Report `stt_tail` separately for transparency; tuning `DG_ENDPOINTING_MS` or testing `640x360` are the next levers.

---

## Phase 4 — UI Automation Grounding, STT Tuning & Demo Reliability

18. **Pixel-only grounding missed tightly packed IDE filenames (`executor.py` -> `bench_ttft.py`) —**
    * **Challenge:** Downscaling `2880x1620` to `768x432` (3.75x per axis, 14x fewer pixels) shrank VS Code Explorer filenames to ~5–6 px tall, with neighboring rows only `13–14` normalized `[0, 1000]` units apart (`bench_concurrent.py @ y=144`, `bench_sweep.py @ y=157`, `bench_ttft.py @ y=171`). On live run `14:15:21` (`epoch=2`), Deepgram heard `"Click on executor.py."` cleanly with `mae=0.0` and `stale=False`, yet `Qwen3-VL-4B` clicked `x=106, y=308` (`bench_ttft.py`) instead of `executor.py`.

    * **Tackled:** Added background Windows UI Automation grounding (`src/cua/perception/uia.py`) using `comtypes` + `UIAutomationCore.dll` (zero new packages). Scans only the foreground window via a single `FindAllBuildCache` COM pass across 7 interactive control types (`button`, `edit`, `link`, `list_item`, `menu_item`, `tab`, `tree_item`) every `0.75s` (`~65–72 ms` avg scan, `164–168` elements, `0` errors, `0 ms` on the inference critical path). Added underscore/dash-stripped fuzzy matching (so `"benchsweep.py"` matches `bench_sweep.py`) and short-name tie-breaking. Live run `14:32:11` grounded `executor.py [404,55]`, `listener.py [83,489]`, and `engine.py [318,55]` accurately.

19. **25-element UIA prompt bloat caused `TTL=1400ms` to drop 8/9 actions —**
    * **Challenge:** The first UIA run (`14:32:11`) injected all `25` visible elements plus window title on every call—including `"Scroll down."` / `"Scroll up."`—adding ~400–600 prompt tokens. That pushed `TTFT` from `~760 ms` to `1148–1795 ms` and `frame_age` to `1406–2035 ms`, causing `TTL=1400ms` to silently drop `8/9` commands (`stale_ttl=8`, `ok=1`).

    * **Tackled:** Lowered default `UIA_MAX_ELEMENTS` from `25` -> `5`, switched `format_hint()` to send **only matching items (`score >= 20`)** in a compact `name (type) [x,y]` format, and skipped UIA hints entirely on `scroll`/`noop` intents (`0` extra tokens). Also raised `ACTION_TTL_MS` to **`5000 ms`**—since TTL is strictly a pass/drop cutoff (adds `0 ms` waiting) and the `64x64` `patch_mae` guard still aborts clicks on real visual shifts. Combined with UIA grounding, this brought a major improvement in live agent reliability and task completion; further latency reduction remains possible by experimenting with faster or stronger models.

20. **Silent patch-guard indentation bug, `warmup()` syntax error & typing mismatches —**
    * **Challenge:** In `executor.py`, the `64x64` `patch_mae` block and `self.stale_ttl_aborted += 1` were accidentally indented inside `elif frame_age_ms > self.action_ttl_ms:` after `stale_reason = "ttl_exceeded"`, making both unreachable (`patch_mae` stayed `None` and `stale_ttl` never incremented). Separately, `engine.py` had a missing closing `)` in `warmup()` (breaking imports in both `engine.py` and `agent.py`), `listener.py` typed `tail_ms: float | None = None` against `update_transcript(..., stt_tail_ms: float = 0.0)`, and `agent.py` was missing `patch_mae` in `_on_result` plus a space before `stale_visual`.

    * **Tackled:** Unindented the patch guard and moved `stale_ttl_aborted += 1` into the `elif` branch (verified `visual_shift` at `mae=200.0`, static at `mae=0.0`, and `ttl_exceeded`), added the missing `)` in `engine.py`, changed `tail_ms: float = 0.0` in `listener.py`, and updated `agent.py` logging to always print `mae={res.get('patch_mae')}`.

21. **Deepgram Nova-3 formatting, numerals & `utterance_end` fallback wait —**
    * **Challenge:** Raw Nova-3 output transcribed spoken math as words (`"twenty eight plus two"`) and `6/9` commands in `14:32:11` fell back to `utterance_end` (`853–3854 ms` `stt_tail`) because background noise/breathing prevented energy-based VAD from hitting `400 ms` of pure silence for `speech_final`.

    * **Tackled:** Enabled `language=en-US`, `smart_format=true`, `numerals=true`, and `no_delay=true` (env-configurable in `config.py`). Verified clean digit formatting (`"Do 28 plus 32"`, `"calculate 28 plus 32"`) and accurate filename transcription (`"Click on executor.py."`). Next step to cut `utterance_end` waits: lower `DG_ENDPOINTING_MS` + add a local flush timer on Nova-3, or migrate to **Deepgram Flux (`/v2/listen`)** for semantic end-of-turn detection (`~260 ms` p50), `EagerEndOfTurn`/`TurnResumed` speculative VLM triggering, and dynamic mid-stream `keyterm` updates.

22. **Intermittent `.local` mDNS resolution failures on Windows —**
    * **Challenge:** `http://Granths-MacBook-Air.local:8080/v1` intermittently failed with `[Errno 11001] getaddrinfo failed` and `timed out` on Windows Wi-Fi due to flaky mDNS/Bonjour resolution.

    * **Tackled:** Switched back to the direct LAN IP (`http://192.168.1.8:8080/v1`, matching `config.py` default) to skip mDNS lookup for fast, reliable connections during live testing and demos.

---

## Run Progression Summary (`768x432`, `Qwen3-VL-4B-Instruct-4bit`)

| Run | Arch / Backend | Trials | TTFT P50 | 1st Cmd P50 | Total P50 | Total P95 | Non-VLM |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `phase1_baseline` *(actual 1024)* | sequential / `mss` | 5 | 895.5 | 1238.7 | 1336.1 | 1356.4 | 97.4 ms |
| `phase1_baseline_768x432` *(Ph 1)* | sequential / `mss` | 5 | 556.2 | 914.6 | 961.2 | 966.5 | 46.6 ms |
| `phase1_baseline_768x432` *(Ph 3.1)* | sequential / `mss` | 5 | 607.6 | 978.0 | 1025.5 | 1037.3 | 47.5 ms |
| `phase2_concurrent` *(Ph 3.1, 26 FPS)* | 4-loop / `mss` | 5 | 673.9 | 1031.1 | 1033.0 | 1083.0 | 1.9 ms |
| `phase2_concurrent` *(Ph 3.2, 13 FPS)* | 4-loop / `mss` | 5 | 630.4 | 991.6 | 993.1 | 1018.3 | 1.5 ms |
| **`phase2_concurrent` *(Ph 3.4, 30 FPS)*** | **4-loop / `dxcam`** | **5** | **634.2** | **967.2** | **971.5** | **1018.9** | **4.3 ms** |
| `phase2_concurrent` *(Ph 4, 29.9 FPS)* | 4-loop / `dxcam` (no UIA) | 5 | 636.4 | 981.5 | 984.1 | 995.6 | 2.6 ms |
| `phase2_voice` *(Ph 3.3, 13 FPS)* | 4-loop / `mss` (live) | 9 cmds* | 834.5 | 1213.2 | 1215.3* | 1300.0* | 1.9 ms |
| `phase2_voice` *(Ph 4, 29.9 FPS)* | 4-loop / `dxcam` (no UIA) | 2 cmds* | 796.6 | 1057.0 | 1064.5* | 1130.8* | 7.5 ms |
| `phase2_voice` *(Ph 4, 30.6 FPS)* | 4-loop / `dxcam` (25-item UIA†) | 9 cmds* | 1188.6 | 1576.2 | 1578.9* | 1851.3* | 2.7 ms |

*\*Live voice rows show 1st-command latency (`is_first_cmd=True`); excludes Deepgram `stt_tail`.*
*†Before trimming UIA hint to `<=5` matched items (0 for scroll) and raising `ACTION_TTL_MS=5000` (which fixed the `8/9` TTL drops and greatly improved completion).*