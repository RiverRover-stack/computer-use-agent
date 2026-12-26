# Architecture & Implementation

Building a real-time Computer-Use Agent (CUA) isn't just about picking a smart AI model. It's mostly a systems problem: how do you watch a screen, listen to a human voice, ask a vision model what to do, and click the right button—all in about a second—without the whole thing tripping over itself?

Here is the story of how I designed and built this system, kept simple enough that any first-year CS student can follow how the pieces fit together.

---

## 1. The Starting Point: Why a Simple Loop Fails

My first version (Phase 1) was a straightforward **sequential loop**—just like a single-lane road:

1. Take a screenshot (`mss`).

2. Resize and compress it to JPEG.
3. Send it over Wi-Fi to the AI model (`Qwen3-VL-4B-Instruct-4bit` running on a Mac via `mlx_vlm.server`).
4. Wait for the full answer.
5. Move the mouse and click.

It worked, and at `768x432` resolution it finished in around `961–1025 ms`. **The problem?** Everything blocked everything else. While the script was taking a screenshot, it wasn't listening. While it was waiting for the AI, it didn't know if the user changed their mind or if a popup just covered the button it was about to click.

To make it feel responsive—closer to a real-time assistant—I had to break that single-lane road into **four independent loops** running at the same time.

---

## 2. The 4-Loop Architecture

```text
  [1. OBSERVE Thread]                [2. LISTEN Async Loop]
  dxcam @ 30 FPS (2880x1620)         Deepgram Nova-3 WebSocket
  Downscale -> 768x432 BGRA          Live mic -> INTERIM / FINAL
           |                                   |
           v                                   v
   LatestFrameSlot                       IntentState
  (Single-Slot Buffer)                (epoch_id + barge-in)
           \                                   /
            \                                 /
             v                               v
           [3. INFER Async Loop]  (Mac LAN: Qwen3-VL-4B)
           Lazy JPEG encode -> Stream NDJSON line-by-line
           Cancels immediately if epoch_id changes
                             |
                             v
                    ActionCommand Queue
                             |
                             v
           [4. EXECUTE Async Loop]  (Safety Gate + pynput)
           1. epoch_id match?       3. 64x64 pixel-patch MAE <= 12?
           2. frame_age <= 1500ms?  4. Scale [0,1000] & clamp scroll
                             |
                             v
                     OS Mouse / Keyboard
```

All four loops talk through tiny, thread-safe shared objects (`src/cua/state.py`) instead of calling each other directly.

---

## 3. Walking Through Each Loop (and What Broke Along the Way)

### Loop 1: Observe (`src/cua/perception/observer.py`)
* **The Job:** Keep a fresh screenshot ready at all times so the AI never has to wait for a capture.

* **The Single-Slot Conflating Buffer (`LatestFrameSlot`):** Instead of pushing screenshots into a queue (which would pile up and eat RAM), `ScreenObserver` writes to a single slot. Think of it like a whiteboard: every new frame wipes the old one. When the AI needs a picture, it grabs whatever is on the whiteboard *right now*.
* **Lazy JPEG Encoding:** Early on, compressing every frame to JPEG wasted CPU. Now, `ScreenObserver` only downscales to `768x432` BGR. The JPEG + Base64 encoding happens *lazily*—only when `infer()` actually pulls a frame to send, and it takes just `~1–3 ms`.
* **From `mss` to `dxcam`:** Initially I used `mss` (Windows GDI), which maxed out around `26 FPS` and hogged CPU. Switching to `dxcam` (Windows DirectX Desktop Duplication) hit `30.0 FPS` with `~1 ms` grab time because DirectX skips unchanged frames when the screen is idle.
* **The Immutability Catch:** When `dxcam` returned `None` on an idle screen, my first fix updated `captured_at` *in place* so the frame wouldn't expire. That accidentally overwrote the timestamp of a frame still being used by an in-flight AI call. Wrapping idle refreshes with `dataclasses.replace()` fixed it so every in-flight frame keeps its true age.

### Loop 2: Listen (`src/cua/audio/listener.py`)
* **The Job:** Stream live microphone audio (`16 kHz` PCM in `40 ms` chunks) to Deepgram Nova-3 over a WebSocket and turn speech into commands.

* **Why We Trigger on `speech_final`:** Live `INTERIM` words jump around mid-sentence (*"Fine."* -> *"Bye."* -> *"Fine. Okay. Bye."*). Triggering the AI on `speech_final` (with `UtteranceEnd` as fallback) stops the Mac from burning time on half-heard guesses.
* **The Barge-In Fix:** Every new user command bumps a counter called `epoch_id`. If you interrupt mid-flight, `epoch_id` increments and cancels the old AI call. At first, I tied barge-in to Deepgram's raw `SpeechStarted` (VAD) event—which detects *any* sound before words exist. Result: pressing `Alt+Tab` or clicking my mouse cancelled my own voice commands. Moving barge-in to trigger only on **actual spoken words** (and filtering out filler like *"okay"* or *"yeah"*) killed the false cancellations.

### Loop 3: Infer (`src/cua/inference/engine.py`)
* **The Job:** Grab the latest frame + user transcript, send them to `Qwen3-VL-4B-Instruct-4bit` on the Mac, and stream back actions.

* **NDJSON Line-by-Line Streaming:** Instead of waiting for the AI to finish its entire reply, the model outputs **NDJSON** (one JSON object per line, e.g., `{"action":"scroll","dy":-3}`). As soon as line 1 arrives, `NDJSONStreamParser` pushes it straight to `execute()` while line 2 is still generating.
* **Warmup & Pre-Flight Checks:** The very first request to a cold Mac server took over `4 seconds` (Metal kernel compilation). Every run now does a 2-second `/v1/models` health check and one unlogged `warmup()` call before starting the clock.

### Loop 4: Execute (`src/cua/execution/executor.py`)
* **The Job:** Turn JSON into real mouse/keyboard actions (`pynput`)—but **only** if it's still safe to act.

* **Normalized `[0, 1000]` Coordinates:** Early on, the AI mixed up raw pixels and normalized numbers across resolutions. Locking the prompt and Pydantic schema strictly to `[0, 1000]` (`0,0` = top-left, `1000,1000` = bottom-right) decouples the AI from screen size. `to_screen_coords()` scales it to my `2880x1620` monitor right before clicking.
* **Four Safety Guards Before Any Click:**
  1. **Epoch Guard:** Did `epoch_id` change while the AI was thinking? If yes, drop it (`stale_epoch`).
  2. **TTL Guard:** Is the screenshot older than `ACTION_TTL_MS=1500 ms`? If yes, drop it (`ttl_exceeded`).
  3. **Visual Staleness Guard (`64x64` Pixel-Patch MAE):** What if a popup appeared or the page scrolled *right under* the target click spot? Before clicking, `execute()` crops a `64x64` square around `(x, y)` from the frame the AI saw and compares it to the latest frame from `ScreenObserver`. If the average pixel difference (MAE) is over `12.0`, it aborts (`visual_shift`).
  4. **Scroll Clamping + `noop` + Kill Switch:** In an early test, the AI tried to scroll `dy=500` (which would slam straight to the top of the page). `execute()` now clamps scroll steps to `[-10, 10]`, `SYSTEM_PROMPT` tells the model to return `noop` for casual questions, and `Ctrl+Shift+K` kills the entire agent cleanly at any moment.

---

## 4. Key Configuration Snapshot (`.env`)

| Setting | Value | Why |
| :--- | :--- | :--- |
| `CAPTURE_BACKEND` | `dxcam` | Hits `30.0 FPS` at `~1 ms` grab time without starving CPU |
| `CAPTURE_WIDTH` / `HEIGHT` | `768` x `432` | Keeps UI text readable while staying under 1s VLM time |
| `ACTION_TTL_MS` | `1500` | Gives `~450-530 ms` headroom on `dxcam` while catching stale follow-ups |
| `PATCH_SIZE` / `PATCH_MAE_THRESHOLD` | `64` / `12.0` | Catches real UI shifts (`24+` MAE) without false drops on static screens (`0–9` MAE) |
| `DRY_RUN` | `true` / `false` | Safety switch to verify coordinates and guards before live clicks |