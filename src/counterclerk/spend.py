"""What a call may cost, set aside before it is made."""

import json
import logging
import math
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from anthropic.types import Usage

from counterclerk.db import Pool
from counterclerk.identity import Identity

log = logging.getLogger(__name__)

# Covers what the API adds around a request, such as its own text about tools.
OVERHEAD_TOKENS = 2_000
# Above this many input tokens Haiku 5.5 costs five times as much. No conversation here should
# come near it, so none may.
MAX_INPUT_TOKENS = 100_000


@dataclass(frozen=True)
class Price:
    """US dollars per million tokens, which is also micro-dollars per token."""

    fresh: float
    cache_write: float
    cache_read: float
    output: float


# platform.claude.com/docs/en/about-claude/pricing, read on 2026-12-24.
PRICES = {
    "claude-haiku-5-5": Price(0.10, 0.125, 0.01, 0.50),
    "claude-sonnet-5-6": Price(2.00, 2.50, 0.10, 10.00),
    "claude-opus-5-6": Price(4.00, 5.00, 0.20, 20.00),
}


# One US cent is more than any answer here has cost, tools and all.
AN_ANSWER = 10_000


class NoBudget(Exception):
    """The worst case of this call does not fit under a cap, or this shop gets no live calls."""


class TooLong(Exception):
    """The request is past the size this project prices."""


def worst_case(request: dict[str, Any]) -> int:
    """Micro-dollars this request cannot exceed.

    A token is at least one byte, so the bytes sent bound the tokens read. Everything is priced as
    a cache write, the dearest way to be read, and the answer as if it used all of max_tokens.
    """
    tokens = len(json.dumps(request, ensure_ascii=False).encode()) + OVERHEAD_TOKENS
    if tokens > MAX_INPUT_TOKENS:
        raise TooLong(tokens)
    price = PRICES[request["model"]]
    answer = int(request["max_tokens"])
    return math.ceil(tokens * price.cache_write + answer * price.output)


def actual(model: str, usage: Usage) -> int:
    price = PRICES[model]
    return math.ceil(
        usage.input_tokens * price.fresh
        + (usage.cache_creation_input_tokens or 0) * price.cache_write
        + (usage.cache_read_input_tokens or 0) * price.cache_read
        + usage.output_tokens * price.output
    )


class Meter:
    """Nothing reaches the model without going through here first."""

    def __init__(self, pool: Pool, *, day_usd: float, month_usd: float) -> None:
        self._pool = pool
        self._day = math.floor(day_usd * 1_000_000)
        self._month = math.floor(month_usd * 1_000_000)
        self.halted = False

    async def reserve(self, who: Identity, request: dict[str, Any]) -> UUID:
        if self.halted:
            raise NoBudget
        call, micros = uuid4(), worst_case(request)
        async with self._pool.connection() as conn:
            cursor = await conn.execute(
                "select spend.reserve(%s, %s, %s, %s, %s, %s, %s) as ok",
                (
                    call,
                    who.workspace,
                    who.conversation,
                    request["model"],
                    micros,
                    self._day,
                    self._month,
                ),
            )
            row = await cursor.fetchone()
        if row is None or not row["ok"]:
            raise NoBudget
        return call

    async def has_room(self, workspace: UUID) -> bool:
        """Whether a customer of this shop who writes now can expect a live answer."""
        if self.halted:
            return False
        async with self._pool.connection() as conn:
            cursor = await conn.execute(
                "select spend.fits(%s, %s, %s, %s) as ok",
                (workspace, AN_ANSWER, self._day, self._month),
            )
            row = await cursor.fetchone()
        return row is not None and bool(row["ok"])

    async def settle(self, call: UUID, request: dict[str, Any], usage: Usage) -> None:
        spent, bound = actual(request["model"], usage), worst_case(request)
        if spent > bound:
            # The caps rest on that bound. If it is ever wrong, stop spending until someone looks.
            self.halted = True
            log.error("a call cost %s micro-dollars, above its bound of %s", spent, bound)
        await self._close(call, spent, usage.to_json(indent=None))

    async def void(self, call: UUID) -> None:
        await self._close(call, None, None)

    async def _close(self, call: UUID, micros: int | None, usage: str | None) -> None:
        async with self._pool.connection() as conn:
            await conn.execute("select spend.settle(%s, %s, %s::jsonb)", (call, micros, usage))
