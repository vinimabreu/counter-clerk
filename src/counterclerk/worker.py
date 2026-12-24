"""Runs the agent and the approved requests in the background, and finds what a restart left."""

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any
from uuid import UUID

from counterclerk.agent import Agent
from counterclerk.db import Pool
from counterclerk.desk import Desk
from counterclerk.identity import Identity

log = logging.getLogger(__name__)

SWEEP_SECONDS = 30


class Worker:
    """The database is the queue. A nudge only saves the wait until the next sweep."""

    def __init__(self, pool: Pool, agent: Agent, desk: Desk) -> None:
        self._pool = pool
        self._agent = agent
        self._desk = desk
        self._tasks: set[asyncio.Task[None]] = set()

    def answer(self, who: Identity) -> None:
        self._start(self._agent.work(who))

    def carry_out(self, workspace: UUID, ref: int) -> None:
        self._start(self._desk.carry_out(workspace, ref))

    async def sweep(self) -> None:
        """Pick up everything unfinished. Claims and statuses keep it from being done twice."""
        async with self._pool.connection() as conn:
            await conn.execute("select shop.purge_expired_workspaces()")
            cursor = await conn.execute("select * from shop.unfinished_conversations()")
            conversations = await cursor.fetchall()
            cursor = await conn.execute("select * from shop.unfinished_requests()")
            requests = await cursor.fetchall()
        for c in conversations:
            self.answer(Identity(c["workspace_id"], c["customer_id"], c["conversation_id"]))
        for r in requests:
            self.carry_out(r["workspace_id"], r["ref"])

    async def run(self) -> None:
        while True:
            try:
                await self.sweep()
            except Exception:
                log.exception("a sweep failed")
            await asyncio.sleep(SWEEP_SECONDS)

    async def idle(self) -> None:
        while self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await self.idle()

    def _start(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._done)

    def _done(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()):
            log.error("background work failed", exc_info=error)
