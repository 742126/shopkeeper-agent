"""Share exact query encodings only among nodes running in the same graph call."""

import asyncio
from typing import Protocol


class QueryEncoder(Protocol):
    async def aembed_query(self, text: str) -> list[float]: ...


class RequestEmbeddings:
    """One event loop, one request. Never store questions in a process-wide cache."""

    def __init__(self, encoder: QueryEncoder):
        self._encoder = encoder
        self._tasks: dict[str, asyncio.Task[list[float]]] = {}
        self._closed = False

    async def __aenter__(self):
        if self._closed:
            raise RuntimeError("Query scope is closed")
        return self

    async def __aexit__(self, *exc):
        self._closed = True
        tasks = tuple(self._tasks.values())
        self._tasks.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def aembed_query(self, text: str) -> list[float]:
        if self._closed:
            raise RuntimeError("Query scope is closed")
        task = self._tasks.get(text)
        # No suspension between lookup and publication on this event loop.
        if task is None or (
            task.done() and (task.cancelled() or task.exception() is not None)
        ):
            task = asyncio.create_task(self._encoder.aembed_query(text))
            self._tasks[text] = task
        # One cancelled branch must not cancel a sibling's in-flight request.
        return list(await asyncio.shield(task))
