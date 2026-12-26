# Real-Time Voice-Controlled Computer-Use Agent (CUA)

A low-latency, concurrent **4-loop Computer-Use Agent** that watches a Windows desktop at **30 FPS**, listens to live speech via **Deepgram Nova-3**, grounds tiny UI targets with **Windows UI Automation**, streams structured NDJSON actions from a local **Qwen3-VL-4B** model over LAN, and executes mouse/keyboard actions behind multi-layer safety guards.

---

## Table of Contents

- [Overview](#overview)
- [Key Features](#key-features)
- [Architecture](#architecture)
- [Performance Highlights](#performance-highlights)
- [Documentation](#documentation)
- [Project Structure](#project-structure)
- [Prerequisites](#prerequisites)
- [Setup & Installation](#setup--installation)
- [Configuration](#configuration)
- [Usage](#usage)
- [Safety & Guardrails](#safety--guardrails)
- [Troubleshooting](#troubleshooting)
- [Roadmap](#roadmap)
- [License](#license)

---

## Overview

Most naive screen agents run in a blocking sequential loop: *capture → encode → wait for model → click*. While waiting on the model, they cannot hear interruptions, detect shifting UI elements, or avoid building frame backlogs.

This project splits the pipeline into **independent concurrent loops** communicating through lock-safe single-slot buffers and `asyncio` events—cutting non-VLM critical-path overhead by **~96%** (`47.5 ms` → `~1.5–4.3 ms`) while adding spoken barge-in cancellation, Windows UI Automation grounding, and pixel-level click safety checks.

---

## Key Features

- **30 FPS Zero-Backlog Perception:** Background `ScreenObserver` thread supports DirectX Desktop Duplication (`dxcam`, default target 30 FPS @ `~1–4 ms` grab) and `mss` fallback, storing only the newest frame in `LatestFrameSlot` (single-slot conflating buffer).
- **Streaming Voice Input & Smart Barge-In:** `DeepgramListener` streams 16 kHz mono audio to Deepgram Nova-3 (`smart_format`, `numerals`, `no_delay`, `language=en-US`). Raw VAD noise and standalone filler words (`"okay"`, `"yeah"`) are suppressed; real spoken commands and interrupts (`"no"`, `"stop"`, `"wait"`) immediately bump `epoch_id` and cancel in-flight VLM inference.
- **Background Windows UI Automation Grounding:** `UIAutomationObserver` caches foreground window elements via `comtypes` + `UIAutomationCore.dll` (`FindAllBuildCache`, `0 ms` on the inference critical path) and injects only the **top 5 matching elements** with normalized `[x, y]` coordinates (skipping hints entirely for `scroll`/`noop` intents to keep TTFT low).
- **Streaming NDJSON Inference & JSON Repair:** `InferenceEngine` streams tokens from an OpenAI-compatible `mlx_vlm.server` endpoint, parses complete JSON lines on the fly, and repairs common small-VLM syntax drift (`_clean_and_repair_json`) before Pydantic validation.
- **Multi-Layer Execution Safety:** `ActionExecutor` validates `epoch_id` match, `ACTION_TTL_MS`, a `64×64` local pixel-patch MAE visual-shift guard, scroll clamping (`[-10, 10]`), `DRY_RUN` mode, and a global `Ctrl+Shift+K` kill switch.
- **Structured Experiment Logging:** Every run saves `config.json`, `metrics.jsonl`, and `summary.json` under `experiments/runs/` with P50/P95 latency breakdowns and Git commit hashes.

---

## Architecture

```text
  [1. OBSERVE Thread]                 [2. LISTEN Async Loop]
  dxcam / mss (2880x1620 -> 768x432)  Deepgram Nova-3 WebSocket
           |                                     |
           v                                     v
    LatestFrameSlot                         IntentState
  (Single-Slot Buffer)                 (epoch_id + barge-in)
           |                                     |
           |   [UIAutomationObserver Thread]     |
           |   comtypes UIA (0.75s poll, <=5)    |
           |                 |                   |
           +-----------------+-------------------+
                             v
           [3. INFER Async Loop] (LAN: Qwen3-VL-4B-Instruct-4bit)
           Lazy JPEG encode -> Stream NDJSON -> JSON repair
           Cancels immediately on spoken barge-in
                             |
                             v
                    ActionCommand Queue
                             |
                             v
           [4. EXECUTE Async Loop] (Safety Gate + pynput)
           1. epoch_id match?       3. 64x64 patch MAE <= 12?
           2. frame_age <= TTL?     4. Scale [0,1000] & clamp scroll
                             |
                             v
                     OS Mouse / Keyboard
```

For the full design walkthrough, see [experiments/ARCHITECTURE.md](experiments/ARCHITECTURE.md).

---

## Performance Highlights

Measured on `768×432` JPEG (`q=70`) with `mlx-community/Qwen3-VL-4B-Instruct-4bit` over LAN (Windows client → Mac server):

| Run / Configuration | Arch / Backend | TTFT P50 | 1st Cmd P50 | Total P50 | Total P95 | Non-VLM Overhead |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| Phase 1 Baseline (`1024×576`) | sequential / `mss` | 895.5 ms | 1238.7 ms | 1336.1 ms | 1356.4 ms | 97.4 ms |
| Phase 1 Baseline (`768×432`) | sequential / `mss` | 607.6 ms | 978.0 ms | 1025.5 ms | 1037.3 ms | 47.5 ms |
| Phase 2 Concurrent (`13 FPS` cap) | 4-loop / `mss` | 630.4 ms | 991.6 ms | 993.1 ms | 1018.3 ms | 1.5 ms |
| **Phase 3.4 Concurrent (`30 FPS`)** | **4-loop / `dxcam`** | **634.2 ms** | **967.2 ms** | **971.5 ms** | **1018.9 ms** | **4.3 ms** |
| **Phase 4 Concurrent (`29.9 FPS`)** | **4-loop / `dxcam`** | **636.4 ms** | **981.5 ms** | **984.1 ms** | **995.6 ms** | **2.6 ms** |

*Note: Post-STT metrics exclude Deepgram's end-of-speech wait (`stt_tail`). UI Automation scanning runs asynchronously at `~65–72 ms` every `0.75 s` (`0 ms` on the inference critical path).*

---

## Documentation

| Document | Description |
| :--- | :--- |
| [ARCHITECTURE.md](experiments/ARCHITECTURE.md) | Deep-dive into the 4-loop concurrent architecture and shared state design |
| [BENCHMARKS.md](experiments/BENCHMARKS.md) | Narrative walkthrough of latency sweeps, contention discoveries, and `dxcam` gains |
| [CHALLENGES.md](experiments/CHALLENGES.md) | Running log of 22 technical challenges (`17 Solved · 3 Partial · 2 Open`) from Phase 0 to Phase 4 |
| [FINDINGS.md](experiments/FINDINGS.md) | Verified engineering findings and trade-offs from benchmarking and live tests |
| [COMPARISON.md](experiments/COMPARISON.md) | Auto-generated latency comparison table across logged runs |
| [EXPERIMENTS.md](experiments/EXPERIMENTS.md) | Early Phase 0 probe and resolution-sweep decision notes |

---

## Project Structure

```text
scogoai-cua-assignment/
├── pyproject.toml                  # Project metadata & dependencies (uv / Python >=3.11)
├── experiments/                    # Docs, comparison tables, and logged run artifacts
│   ├── ARCHITECTURE.md
│   ├── BENCHMARKS.md
│   ├── CHALLENGES.md
│   ├── COMPARISON.md
│   ├── EXPERIMENTS.md
│   ├── FINDINGS.md
│   └── runs/                       # Per-run config.json, metrics.jsonl, summary.json
├── scripts/
│   ├── bench_ttft.py               # Initial VLM TTFT probe
│   ├── bench_sweep.py              # Resolution sweep benchmark
│   ├── bench_concurrent.py         # Automated 5-intent concurrent benchmark
│   ├── summarize_experiments.py    # Regenerates experiments/COMPARISON.md
│   ├── test_observe.py             # Standalone screen observer test
│   └── test_listen.py              # Standalone Deepgram Nova-3 mic test
└── src/cua/
    ├── agent.py                    # Main 4-loop orchestrator & Ctrl+Shift+K kill switch
    ├── baseline.py                 # Phase 1 sequential baseline runner
    ├── config.py                   # Typed env-backed Settings dataclass
    ├── state.py                    # LatestFrameSlot, IntentState, filler/barge-in logic
    ├── types.py                    # Pydantic Action model & coordinate scaling
    ├── audio/
    │   └── listener.py             # Deepgram Nova-3 streaming WebSocket client
    ├── perception/
    │   ├── observer.py             # ScreenObserver (dxcam / mss)
    │   └── uia.py                  # UIAutomationObserver & LatestUIContext (Windows COM)
    ├── inference/
    │   └── engine.py               # Streaming NDJSON VLM client & JSON repair helper
    ├── execution/
    │   └── executor.py             # Safety guards (epoch, TTL, 64x64 patch MAE) & pynput
    └── benchmark/
        └── logger.py               # ExperimentLogger (config, JSONL metrics, summary)
```

---

## Prerequisites

- **OS:** Windows 10/11 (client running capture, UI Automation, mic, and input execution).
- **Python:** `>= 3.11` with [`uv`](https://docs.astral.sh/uv/) installed.
- **VLM Server:** An OpenAI-compatible vision endpoint (e.g., `mlx_vlm.server` running `mlx-community/Qwen3-VL-4B-Instruct-4bit` on a LAN Mac kept awake with `caffeinate -dimsu`).
- **Deepgram API Key:** Required for live voice mode (`DEEPGRAM_API_KEY`).
- **Hardware:** Working microphone; same LAN/Wi-Fi for low-latency VLM calls.
- **Optional Capture Backend:** `dxcam` (for DirectX Desktop Duplication 30 FPS capture); falls back cleanly to `mss`.

---

## Setup & Installation

1. **Clone the repository**
   ```powershell
   git clone <your-repo-url>
   cd scogoai-cua-assignment
   ```

2. **Install dependencies with `uv`**
   ```powershell
   uv sync
   ```
   *(If you want the `dxcam` backend and it isn't installed in your environment yet, install it with `uv add dxcam`.)*

3. **Create a `.env` file** in the project root:
   ```env
   # VLM endpoint (prefer direct LAN IP over .local mDNS on Windows)
   VLM_MODE=remote
   VLM_BASE_URL=http://192.168.1.8:8080/v1
   VLM_API_KEY=not-needed
   VLM_MODEL=mlx-community/Qwen3-VL-4B-Instruct-4bit

   # Deepgram Nova-3 STT
   DEEPGRAM_API_KEY=your_deepgram_api_key
   DEEPGRAM_MODEL=nova-3
   DG_LANGUAGE=en-US
   DG_SMART_FORMAT=true
   DG_NUMERALS=true
   DG_NO_DELAY=true
   DG_ENDPOINTING_MS=300
   DG_SAMPLE_RATE=16000

   # Capture & perception
   CAPTURE_BACKEND=dxcam
   CAPTURE_WIDTH=768
   CAPTURE_HEIGHT=432
   JPEG_QUALITY=70
   TARGET_FPS=30
   DIFF_THRESHOLD=2.0

   # UI Automation grounding
   ENABLE_UIA=true
   UIA_MAX_ELEMENTS=5
   UIA_POLL_INTERVAL_S=0.75

   # Safety & execution
   DRY_RUN=true
   ACTION_TTL_MS=5000
   ENABLE_PATCH_GUARD=true
   PATCH_SIZE=64
   PATCH_MAE_THRESHOLD=12.0
   ```

4. **Verify connectivity & components**
   ```powershell
   uv run python scripts/test_observe.py
   uv run python scripts/test_listen.py
   ```

---

## Configuration

All runtime settings are loaded from environment variables (or `.env`) via [src/cua/config.py](src/cua/config.py):

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `VLM_MODE` | `remote` | `remote` for real OpenAI-compatible VLM, `mock` for offline testing |
| `VLM_BASE_URL` | `http://192.168.1.8:8080/v1` | LAN VLM server URL (direct IP recommended over `.local`) |
| `VLM_MODEL` | `mlx-community/Qwen3-VL-4B-Instruct-4bit` | Vision-language model identifier |
| `CAPTURE_BACKEND` | `mss` | Screen capture backend (`dxcam` or `mss`) |
| `CAPTURE_WIDTH` / `CAPTURE_HEIGHT` | `768` / `432` | Downscaled frame size sent to the VLM |
| `JPEG_QUALITY` | `70` | JPEG compression quality for lazy encoding |
| `TARGET_FPS` | `30` | Maximum background capture loop rate |
| `DIFF_THRESHOLD` | `2.0` | Mean absolute grayscale diff threshold for screen change |
| `DEEPGRAM_MODEL` | `nova-3` | Deepgram streaming STT model |
| `DG_LANGUAGE` | `en-US` | BCP-47 language tag |
| `DG_SMART_FORMAT` | `true` | Enables punctuation, capitalization, and entity formatting |
| `DG_NUMERALS` | `true` | Converts spoken numbers into digits |
| `DG_NO_DELAY` | `true` | Reduces streaming lookahead latency |
| `DG_ENDPOINTING_MS` | `300` | Silence duration before `speech_final` |
| `ENABLE_UIA` | `true` | Enables background Windows UI Automation hints |
| `UIA_MAX_ELEMENTS` | `5` | Max matched UI elements injected into VLM prompt |
| `UIA_POLL_INTERVAL_S` | `0.75` | Background UIA scan interval (seconds) |
| `DRY_RUN` | `true` | Logs actions instead of moving the mouse/typing |
| `ACTION_TTL_MS` | `1500` | Max allowed `frame_age_ms` before dropping an action (`5000` recommended in `.env`) |
| `ENABLE_PATCH_GUARD` | `true` | Enables `64×64` local pixel-diff guard before clicking |
| `PATCH_MAE_THRESHOLD` | `12.0` | Max allowed MAE around target `(x, y)` before `visual_shift` abort |

---

## Usage

### Run the live 4-loop voice agent
```powershell
uv run python -m cua.agent
```
- Speak commands naturally into your mic (e.g., `"Click on executor.py"`, `"Switch to engine.py tab"`, `"Scroll down"`, `"Stop"`).
- Press **`Ctrl+Shift+K`** (global kill switch) or **`Ctrl+C`** to shut down cleanly and print run statistics.
- Start with `DRY_RUN=true` before switching to `DRY_RUN=false` for live mouse/keyboard control.

### Run benchmarks & utilities
```powershell
# Sequential Phase 1 baseline
uv run python -m cua.baseline

# Concurrent 4-loop 5-intent benchmark
uv run python scripts/bench_concurrent.py

# Resolution sweep (1024x576, 768x432, 640x360)
uv run python scripts/bench_sweep.py

# Initial TTFT probe
uv run python scripts/bench_ttft.py

# Regenerate experiments/COMPARISON.md from logged runs
uv run python scripts/summarize_experiments.py
```

---

## Safety & Guardrails

- **Dry-run default:** `DRY_RUN=true` prevents unintended OS clicks until explicitly disabled.
- **Global kill switch:** `Ctrl+Shift+K` halts all loops immediately from any active window.
- **Epoch cancellation:** Spoken barge-ins cancel in-flight inference and drop mismatched actions (`epoch_mismatch`).
- **Frame TTL guard:** Actions older than `ACTION_TTL_MS` are aborted (`ttl_exceeded`).
- **Local visual-shift guard:** Before every click, compares a `64×64` patch around `(x, y)` between the VLM's frame and the latest live frame; aborts on change (`visual_shift`).
- **Scroll & coordinate bounds:** Coordinates are validated to `[0, 1000]` via Pydantic; scroll steps are clamped to `[-10, 10]`.
- **Fail-fast pre-flight check:** Verifies `/models` is reachable before logging a run.

---

## Troubleshooting

- **`.local` hostname timeouts / `getaddrinfo failed`:** Windows mDNS (Bonjour) can be flaky on Wi-Fi. Set `VLM_BASE_URL` to the Mac's direct LAN IP (e.g., `http://192.168.1.8:8080/v1`) and keep the Mac awake with `caffeinate -dimsu`.
- **Actions dropped with `[STALE_DROP:ttl_exceeded]`:** `ACTION_TTL_MS` is purely a pass/drop cutoff (raising it adds `0 ms` latency). Bump it (e.g., `5000`) while keeping `ENABLE_PATCH_GUARD=true`.
- **VLM clicks the wrong tiny file in VS Code:** Ensure `ENABLE_UIA=true` and check `UIA:` stats at shutdown (`errors=0`, `elements > 0`).
- **High `stt_tail` / `src=utterance_end` waits:** Lower `DG_ENDPOINTING_MS` (e.g., `200–300`) or reduce background mic noise.

---

## Roadmap

- **Deepgram Flux (`/v2/listen`) migration:** Replace energy-based VAD/`utterance_end` fallbacks with semantic end-of-turn detection (`~260 ms` p50), speculative VLM triggering via `EagerEndOfTurn`/`TurnResumed`, and dynamic mid-stream `keyterm` updates fed from UIA.
- **Model & quantization experiments:** Evaluate faster or higher-accuracy VLM checkpoints to reduce `TTFT` and improve multi-step reasoning.
- **Automated unit test suite:** Move standalone smoke checks into `tests/` with `pytest`.

---

## License

This project is licensed under the [MIT License](LICENSE).
