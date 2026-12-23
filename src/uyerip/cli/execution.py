import asyncio
import contextlib
import signal
from collections.abc import Awaitable, Callable

from uyerip.cli.context import AppContext
from uyerip.runtime import EventCancelToken, Runtime
from uyerip.services.errors import RunCancelledError
from uyerip.services.ports import CancelToken

type Work[T] = Callable[[Runtime, CancelToken], Awaitable[T]]


def run_command[T](app_context: AppContext, work: Work[T], *, graceful: bool = False) -> T:
    """Run `work` with a runtime inside the event loop and map Ctrl-C to `RunCancelledError`.

    SIGINT cancels the task at once. With `graceful`, the first SIGINT sets the cancel token
    so the run stops gracefully, and the second cancels the task.
    """
    try:
        return asyncio.run(_run(app_context, work, graceful=graceful))
    except KeyboardInterrupt:
        raise RunCancelledError("Cancelled") from None


async def _run[T](app_context: AppContext, work: Work[T], *, graceful: bool) -> T:
    cancel = EventCancelToken()
    task = asyncio.current_task()
    presses = 0

    def on_interrupt() -> None:
        nonlocal presses
        presses += 1
        if task is None or (graceful and presses == 1):
            cancel.cancel()
        else:
            task.cancel()

    loop = asyncio.get_running_loop()
    installed = False
    # Without signal support asyncio.run falls back to KeyboardInterrupt.
    with contextlib.suppress(NotImplementedError, ValueError, RuntimeError):
        loop.add_signal_handler(signal.SIGINT, on_interrupt)
        installed = True

    try:
        async with app_context.runtime_factory(app_context.settings) as runtime:
            return await work(runtime, cancel)
    except asyncio.CancelledError:
        raise RunCancelledError("Cancelled") from None
    finally:
        if installed:
            loop.remove_signal_handler(signal.SIGINT)
