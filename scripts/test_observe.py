import asyncio

from cua.perception.observer import ScreenObserver
from cua.state import LatestFrameSlot


async def main() -> None:
    loop = asyncio.get_running_loop()
    slot = LatestFrameSlot()
    changed_ev = asyncio.Event()
    obs = ScreenObserver(slot, on_screen_change=changed_ev, loop=loop)

    obs.start()
    print("Observing for 6s: keep screen idle for 3s, then drag/scroll a window for 3s...")
    for sec in range(1, 7):
        await asyncio.sleep(1.0)
        s = slot.stats()
        print(
            f"[t={sec}s] fps={s['actual_fps']} | grab={s['avg_grab_ms']}ms | "
            f"diff_op={s['avg_diff_ms']}ms | last_diff={s['last_diff']} | "
            f"captured={s['captured']} changed={s['changed']} overwritten={s['overwritten']}"
        )

    latest = slot.get_latest(mark_consumed=True)
    if latest:
        _, enc_ms, kb = latest.get_jpeg_b64()
        print(f"Lazy JPEG encode: {enc_ms:.1f}ms ({kb:.1f}KB)")
    obs.stop()


if __name__ == "__main__":
    asyncio.run(main())