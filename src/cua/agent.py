from __future__ import annotations

import asyncio
import contextlib

from pynput import keyboard

from cua.audio.listener import DeepgramListener
from cua.benchmark.logger import ExperimentLogger
from cua.config import SETTINGS
from cua.execution.executor import ActionExecutor
from cua.inference.engine import ActionCommand, InferenceEngine, check_vlm_ready
from cua.perception.observer import ScreenObserver
from cua.perception.uia import LatestUIContext, UIAutomationObserver
from cua.state import IntentSnapshot, IntentState, LatestFrameSlot


async def run_agent() -> None:
    if SETTINGS.vlm_mode.lower() != "mock":
        check_vlm_ready(SETTINGS.vlm_base_url)

    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()

    frame_slot = LatestFrameSlot()
    intent_state = IntentState()
    actions_queue: asyncio.Queue[ActionCommand] = asyncio.Queue()

    exp = ExperimentLogger(
        name=f"phase2_voice_{SETTINGS.capture_width}x{SETTINGS.capture_height}",
        config={
            "arch": "concurrent_4loop",
            "model": SETTINGS.vlm_model,
            "vlm_mode": SETTINGS.vlm_mode,
            "resolution": f"{SETTINGS.capture_width}x{SETTINGS.capture_height}",
            "jpeg_q": SETTINGS.jpeg_quality,
            "target_fps": SETTINGS.target_fps,
            "diff_threshold": SETTINGS.diff_threshold,
            "action_ttl_ms": SETTINGS.action_ttl_ms,
            "staleness": "epoch+ttl",
            "voice_trigger": "speech_final",
            "enable_uia": SETTINGS.enable_uia,
            "uia_max_elements": SETTINGS.uia_max_elements,
            "dry_run": SETTINGS.dry_run,
        },
        notes="Phase 2 live 4-loop agent with Deepgram Nova-3, mss, epoch+TTL guard.",
    )

    def _on_intent(snap: IntentSnapshot) -> None:
        if snap.speech_final:
            tail = f"{snap.stt_tail_ms:.0f}ms" if snap.stt_tail_ms is not None else "N/A"
            tag = "SKIP_FILLER" if snap.ignored_filler else "FINAL"
            src = f", src={snap.trigger_source}" if snap.trigger_source else ""
            print(f"[epoch={snap.epoch_id}] {tag}: {snap.text} (stt_tail={tail}{src})")

    def _on_result(res: dict) -> None:
        exp.log_trial(res)
        print(
            f"[epoch={res['epoch_id']}] enc={res['t_encode_ms']}ms | "
            f"TTFT={res['t_ttft_ms']}ms | 1st_cmd={res['t_first_cmd_ms']}ms | "
            f"total={res['t_total_ms']}ms | frame_age={res['frame_age_ms']}ms | "
            f"mae={res.get('patch_mae')} | stale={res['stale_aborted']}"
        )

    observer = ScreenObserver(frame_slot, loop=loop)
    ui_context = LatestUIContext()
    uia_observer = UIAutomationObserver(frame_slot, ui_context) if SETTINGS.enable_uia else None
    listener = DeepgramListener(intent_state, on_event=_on_intent)
    engine = InferenceEngine(frame_slot, intent_state, actions_queue, ui_context=ui_context)
    executor = ActionExecutor(actions_queue, intent_state, frame_slot, on_result=_on_result)

    def _kill() -> None:
        print("\n[KILL_SWITCH] Ctrl+Shift+K pressed — shutting down.")
        loop.call_soon_threadsafe(stop_event.set)

    hotkeys = keyboard.GlobalHotKeys({"<ctrl>+<shift>+k": _kill})
    hotkeys.start()
    observer.start()
    if uia_observer is not None:
        uia_observer.start()

    print(
        f"Started 4-loop agent (mode={SETTINGS.vlm_mode}, res={SETTINGS.capture_width}x{SETTINGS.capture_height}, "
        f"dry_run={SETTINGS.dry_run}, TTL={SETTINGS.action_ttl_ms}ms, uia={SETTINGS.enable_uia})."
    )
    print("Waiting for first frame + VLM warmup...")
    while frame_slot.get_latest() is None:
        await asyncio.sleep(0.05)
    await engine.warmup()
    print("Ready! Speak into your mic. Press Ctrl+Shift+K (or Ctrl+C) to stop.\n")

    tasks = [
        asyncio.create_task(listener.run(stop_event), name="listen"),
        asyncio.create_task(engine.run(stop_event), name="infer"),
        asyncio.create_task(executor.run(stop_event), name="execute"),
    ]
    try:
        await asyncio.gather(*tasks)
    except asyncio.CancelledError:
        pass
    finally:
        stop_event.set()
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        with contextlib.suppress(Exception):
            hotkeys.stop()
        if uia_observer is not None:
            uia_observer.stop()
        observer.stop()
        await engine.close()

        summary = exp.finalize()
        print("\n--- Run Stats ---")
        print("Observer:", frame_slot.stats())
        if uia_observer is not None:
            print("UIA:", ui_context.stats())
        print(
            f"Infer: started={engine.inferences_started} cancelled={engine.inferences_cancelled} "
            f"parse_errors={engine.parse_errors}"
        )
        print(
            f"Execute: ok={executor.executed_count} "
            f"stale_epoch={executor.stale_epoch_aborted} stale_ttl={executor.stale_ttl_aborted} "
            f"stale_visual={executor.stale_visual_aborted}"
        )
        print(f"Saved run to: {exp.run_dir}")
        if "t_total_ms" in summary["metrics"]:
            m = summary["metrics"]["t_total_ms"]
            print(f"Total P50: {m['p50']} ms | P95: {m['p95']} ms")


def main() -> None:
    try:
        asyncio.run(run_agent())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()