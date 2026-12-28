"""A loop that runs beside the app and can be told to look again at once."""

import asyncio
from collections.abc import Awaitable, Callable

from loguru import logger


class Loop:
    """Calls ``step`` for ever. ``step`` returns the seconds until the next call. A failure is
    logged and tried again later: it never ends the loop or reaches the app.

    When the app stops, the step under way is asked to end (``interrupted``) and waited for,
    never cut off: a SQLite call that is cancelled halfway can leave its driver waiting for ever,
    and then the app does not stop at all.
    """

    def __init__(self, name: str, step: Callable[[], Awaitable[float]], retry: float = 60) -> None:
        self._name, self._step, self._retry = name, step, retry
        self._changed: asyncio.Event | None = None  # belongs to the event loop that runs it
        self._stopping = False

    def wake(self) -> None:
        """Settings changed."""
        if self._changed:
            self._changed.set()

    @property
    def interrupted(self) -> bool:
        """For a long step: end soon, there are new settings or the app stops."""
        return self._stopping or (self._changed is not None and self._changed.is_set())

    async def run(self) -> None:
        self._changed, self._stopping = asyncio.Event(), False
        while True:
            self._changed.clear()
            step = asyncio.ensure_future(self._step())
            try:
                wait = await asyncio.shield(step)
            except asyncio.CancelledError:
                self._stopping = True
                await asyncio.wait([step])
                raise
            except Exception as exc:
                # The type only: a database error repeats the row it was about.
                logger.error("{} failed ({}). Trying again", self._name, type(exc).__name__)
                wait = self._retry
            try:
                await asyncio.wait_for(self._changed.wait(), wait)
            except TimeoutError:
                pass
