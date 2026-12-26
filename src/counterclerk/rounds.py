"""What everything that waits for another system shares: how it can fail, and when to try again."""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from psycopg import errors
from psycopg_pool import PoolTimeout

log = logging.getLogger(__name__)

AFTER_TROUBLE_SECONDS = 30


class Unreachable(Exception):
    """The other system cannot be used right now, whatever it is sent."""


class NotNow(Exception):
    """It is there, and does not take this one thing at the moment."""


class Refused(Exception):
    """It will not take this one thing, now or later."""


# What was being sent has nothing to do with these, so everything behind it waits too.
NOT_ITS_FAULT = (errors.OperationalError, PoolTimeout, Unreachable)


class Rounds:
    """Does its steps every so often, sooner after a nudge and later after trouble."""

    def __init__(self, every_seconds: float, *steps: Callable[[], Awaitable[None]]) -> None:
        self._every_seconds = every_seconds
        self._steps = steps
        self._nudge = asyncio.Event()

    def now(self) -> None:
        self._nudge.set()

    async def run(self) -> None:
        while True:
            self._nudge.clear()
            wait = self._every_seconds
            for step in self._steps:
                try:
                    await step()
                except (*NOT_ITS_FAULT, NotNow) as error:
                    log.warning("%s: %s", step.__qualname__, error)
                    wait = AFTER_TROUBLE_SECONDS
                except Exception:
                    log.exception("%s failed", step.__qualname__)
                    wait = AFTER_TROUBLE_SECONDS
            try:
                async with asyncio.timeout(wait):
                    await self._nudge.wait()
            except TimeoutError:
                pass
