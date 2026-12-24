from __future__ import annotations

import asyncio

from cua.benchmark.logger import ExperimentLogger
from cua.config import SETTINGS
from cua.execution.executor import ActionExecutor
from cua.inference.engine import ActionCommand, InferenceEngine, check_vlm_ready
from cua.perception.observer import ScreenObserver
from cua.state import IntentSnapshot, IntentState, LatestFrameSlot

INTENTS = [
    "click the center of the screen",
    "click the top left corner menu area",
    "click the search bar",
    "click the taskbar area at the bottom",
    "click the close button at the top right corner",
]


async def main() -> None:
    if SETTINGS.vlm_mode.lower() != "mock":
        check_vlm_ready(SETTINGS.vlm_base_url)

    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()
    frame_slot = LatestFrameSlot()
    intent_state = IntentState()
    actions_queue: asyncio.Queue[ActionCommand] = asyncio.Queue()

    trial_done = asyncio.Event()
    seen_epochs: set[int] = set()
    active_logger: ExperimentLogger | None = None

    def _on_result(res: dict) -> None:
        if res["epoch_id"] in seen_epochs:
            return
        seen_epochs.add(res["epoch_id"])
        if active_logger is not None:
            active_logger.log_trial(res)
            print(
                f"[{len(seen_epochs)}/5] enc={res['t_encode_ms']}ms | "
                f"TTFT={res['t_ttft_ms']}ms | 1st_cmd={res['t_first_cmd_ms']}ms | "
                f"total={res['t_total_ms']}ms | frame_age={res['frame_age_ms']}ms | "
                f"stale={res['stale_aborted']}"
            )
        trial_done.set()

    def _on_parse_error(intent: IntentSnapshot, raw: str, enc_ms: float, ttft_ms: float, end_ms: float) -> None:
        if intent.epoch_id in seen_epochs:
            return
        seen_epochs.add(intent.epoch_id)
        if active_logger is not None:
            active_logger.log_trial({
                "epoch_id": intent.epoch_id,
                "intent": intent.text,
                "t_capture_ms": 0.0,
                "t_encode_ms": round(enc_ms, 1),
                "t_stt_ms": 0.0,
                "t_ttft_ms": round(ttft_ms, 1),
                "t_first_cmd_ms": round(end_ms, 1),
                "t_exec_ms": 0.0,
                "t_total_ms": round(end_ms, 1),
                "parse_ok": False,
                "stale_aborted": False,
                "raw_output": raw,
            })
        trial_done.set()

    observer = ScreenObserver(frame_slot, loop=loop)
    engine = InferenceEngine(frame_slot, intent_state, actions_queue, on_parse_error=_on_parse_error)
    executor = ActionExecutor(actions_queue, intent_state, frame_slot, on_result=_on_result)

    observer.start()
    while frame_slot.get_latest() is None:
        await asyncio.sleep(0.05)

    infer_task = asyncio.create_task(engine.run(stop_event))
    exec_task = asyncio.create_task(executor.run(stop_event))

    try:
        print("Warming up (1 call, excluded from logs)...")
        await engine.warmup()

        exp = ExperimentLogger(
            name=f"phase2_concurrent_{SETTINGS.capture_width}x{SETTINGS.capture_height}",
            config={
                "arch": "concurrent_4loop",
                "model": SETTINGS.vlm_model,
                "vlm_mode": SETTINGS.vlm_mode,
                "resolution": f"{SETTINGS.capture_width}x{SETTINGS.capture_height}",
                "jpeg_q": SETTINGS.jpeg_quality,
                "action_ttl_ms": SETTINGS.action_ttl_ms,
                "staleness": "epoch+ttl",
                "dry_run": SETTINGS.dry_run,
            },
            notes="Phase 2 automated 5-intent benchmark (identical intents & prompt to Phase 1).",
        )
        active_logger = exp

        print("\nRunning 5 concurrent benchmark trials...")
        for intent in INTENTS:
            trial_done.clear()
            intent_state.on_speech_started()
            intent_state.update_transcript(intent, is_final=True, speech_final=True)
            await asyncio.wait_for(trial_done.wait(), timeout=15.0)
            await asyncio.sleep(0.15)  # let observer advance at least 1-2 fresh frames
    finally:
        stop_event.set()
        for t in (infer_task, exec_task):
            if not t.done():
                t.cancel()
        await asyncio.gather(infer_task, exec_task, return_exceptions=True)
        observer.stop()
        await engine.close()

    summary = exp.finalize()
    print("\nObserver stats:", frame_slot.stats())
    print(f"Saved run to: {exp.run_dir}")
    if "t_total_ms" in summary["metrics"]:
        m = summary["metrics"]["t_total_ms"]
        print(f"Total P50: {m['p50']} ms | P95: {m['p95']} ms")


if __name__ == "__main__":
    asyncio.run(main())