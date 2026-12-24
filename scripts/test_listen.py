import asyncio

from cua.audio.listener import DeepgramListener
from cua.state import IntentSnapshot, IntentState


def show(snap: IntentSnapshot) -> None:
    tag = "FINAL  " if snap.speech_final else ("PARTIAL" if snap.is_final else "INTERIM")
    tail = f" | tail={snap.stt_tail_ms:.0f}ms" if snap.speech_final else ""
    print(f"[epoch={snap.epoch_id}] {tag}: {snap.text}{tail}")


async def main() -> None:
    state = IntentState()
    listener = DeepgramListener(state, on_event=show)
    stop = asyncio.Event()
    print("Speak into your mic (try a pause + new sentence to watch epoch_id bump). Ctrl+C to stop.")
    try:
        await listener.run(stop)
    except KeyboardInterrupt:
        stop.set()


if __name__ == "__main__":
    asyncio.run(main())