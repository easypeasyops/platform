"""Stale while revalidate (PT-133): a page never waits on a source it has read before.
`/api/problems` isn't a page: it reads past this cache (PT-358).

Each source keeps its last answer as `(when it was read, the answer)`. Once that is older
than the source's lifetime, `cached` still hands it back at once and starts one read in the
background, which replaces it when it lands. Only a source with no answer yet (the first
load, or after a failed read dropped it) is read while the page waits; `changes` never is
(PT-432): the page leaves its line out until it is read. So an open tab sees
data up to one lifetime plus one read old, and nothing is read while no one is looking.

A background read is timed with route `none` (app/upstream.py): no page waited on it.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from app import upstream

log = logging.getLogger(__name__)

# The reads in flight, one per source; kept here too so a running task isn't collected.
_running: dict[str, asyncio.Task[None]] = {}


async def cached[T](
    source: str, cache: tuple[float, T] | None, ttl: float, read: Callable[[], Awaitable[T]]
) -> T:
    """`cache`'s answer, read again in the background once older than `ttl` seconds; with no
    cache, `read()`'s answer, waited on."""
    if cache is None:
        return await read()
    if time.monotonic() - cache[0] >= ttl:
        start(source, read)
    return cache[1]


def start(source: str, read: Callable[[], Awaitable[Any]]) -> None:
    """Runs `read()` in the background, unless one for `source` is still running."""
    if source not in _running:
        task = asyncio.create_task(_run(source, read))
        _running[source] = task
        task.add_done_callback(lambda _: _running.pop(source, None))


async def _run(source: str, read: Callable[[], Awaitable[Any]]) -> None:
    upstream.request.set(None)  # this task's copy of the context: no page waits on it
    try:
        await read()
    except Exception:
        log.exception("reading %s in the background failed", source)


async def settle() -> None:
    """Waits for the background reads in flight (for tests)."""
    while _running:
        await asyncio.gather(*_running.values())
