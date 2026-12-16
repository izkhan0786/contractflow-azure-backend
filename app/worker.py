import asyncio
import logging
import signal
from contextlib import suppress

from app.core.config import get_settings
from app.core.container import build_container


async def run() -> None:
    services = await build_container(get_settings())
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()

    def stop(signum: int, frame: object) -> None:
        loop.call_soon_threadsafe(stopped.set)

    signals = (signal.SIGINT, signal.SIGTERM)
    previous = {sig: signal.signal(sig, stop) for sig in signals}
    task = asyncio.create_task(services.ingestion.run())
    try:
        await stopped.wait()
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        await services.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())
