"""Supervise only the listeners owned by a validation run, on its private loop."""

import asyncio


async def supervise_links(services, stop, on_ready, *, startup=3, lifetime=900):
    """Run ordered listener factories until stop, propagating early exits.

    Each factory gets one event. It must set the event once its listener accepts
    requests and release its own clients on cancellation. The owner signals stop
    through its loop, without enumerating or cancelling unrelated loop tasks.
    """
    services = tuple(services)
    if not services:
        raise ValueError("no validation services")
    listeners = []
    stopped = asyncio.create_task(stop.wait())
    owned = [stopped]

    async def wait_for(signal, timeout):
        done, _ = await asyncio.wait(
            {*listeners, stopped, signal}, timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED)
        for task in listeners:
            if task in done:
                if task.cancelled():
                    raise RuntimeError("validation listener cancelled early")
                task.result()
                raise RuntimeError("validation listener returned early")
        if stop.is_set():
            return False
        if signal not in done:
            raise asyncio.TimeoutError("validation listener deadline")
        signal.result()
        return True

    failing = False
    try:
        for start in services:
            if stop.is_set():
                return
            event = asyncio.Event()
            listener = asyncio.create_task(start(event))
            listeners.append(listener)
            ready = asyncio.create_task(event.wait())
            owned.extend((listener, ready))
            if not await wait_for(ready, startup):
                return
        if not stop.is_set():
            on_ready()
            await wait_for(stopped, lifetime)
    except BaseException:
        failing = True
        raise
    finally:
        # A first cancelled listener can complete before another listener has
        # drained a client. Never close the event loop on that first result.
        for task in owned:
            if not task.done():
                task.cancel()
        results = await asyncio.gather(*owned, return_exceptions=True)
        if not failing:
            for result in results:
                if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError):
                    raise result
