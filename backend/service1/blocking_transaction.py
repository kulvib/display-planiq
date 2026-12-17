"""Keep synchronous DB/storage transactions off the ASGI event loop."""
from __future__ import annotations

import asyncio
from starlette.concurrency import run_in_threadpool


async def run_blocking_transaction(function, /, *args, **kwargs):
    """Own a worker until it finishes, including on raw asyncio cancellation.

    A running thread cannot be interrupted safely. In particular, callers must
    not release upload capacity or close an audit lease while its transaction
    is still running. No SQLAlchemy session crosses this boundary.
    """
    worker = asyncio.create_task(run_in_threadpool(function, *args, **kwargs))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        # A second caller cancellation must not abandon the same transaction.
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not worker.cancelled():
            worker.exception()  # retrieve any error; caller cancellation wins
        raise
