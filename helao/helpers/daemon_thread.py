"""Run a blocking call on a daemon thread, awaitable from the event loop."""

import asyncio
import threading
from typing import Callable, Optional


async def run_in_daemon_thread(
    func: Callable[[], object], name: str
) -> Optional[BaseException]:
    """Call ``func()`` on a daemon thread; return what it raised, else ``None``.

    Not ``asyncio.to_thread``: that runs in the default executor, which the loop
    joins at shutdown, so a slow call (an import) would stall exit. A
    ``BaseException`` (``SystemExit`` from a module) is returned, never raised
    into the awaiting task, and always settles the wait.
    """
    loop = asyncio.get_running_loop()
    done = loop.create_future()

    def _run():
        try:
            func()
            result = None
        except BaseException as exc:
            result = exc
        try:
            loop.call_soon_threadsafe(lambda: done.done() or done.set_result(result))
        except RuntimeError:  # loop already closed at shutdown
            pass

    threading.Thread(target=_run, name=name, daemon=True).start()
    return await done
