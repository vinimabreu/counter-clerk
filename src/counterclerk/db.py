"""Connections, and the one way to open a transaction on somebody's behalf."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date

from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

from counterclerk.identity import Identity

type Conn = AsyncConnection[DictRow]
type Pool = AsyncConnectionPool[Conn]


class ShopClosed(Exception):
    """This visitor's copy of the shop has expired or never existed."""


def make_pool(url: str, *, size: int = 8) -> Pool:
    return AsyncConnectionPool(
        url,
        connection_class=AsyncConnection[DictRow],
        kwargs={"row_factory": dict_row},
        min_size=1,
        max_size=size,
        timeout=10,
        open=False,
    )


@asynccontextmanager
async def on_behalf_of(pool: Pool, who: Identity) -> AsyncIterator[tuple[Conn, date]]:
    """One transaction that can see one shop and, for the tools role, one customer in it.

    The settings are local to the transaction, so a pooled connection never carries them over.
    Yields the connection and the shop's own "today".
    """
    async with pool.connection() as conn:
        await conn.execute(
            "select set_config('app.workspace_id', %s, true),"
            " set_config('app.customer_id', %s, true),"
            " set_config('app.conversation_id', %s, true)",
            (str(who.workspace), str(who.customer), str(who.conversation)),
        )
        cursor = await conn.execute(
            "select business_date from shop.workspaces where expires_at > now()"
        )
        row = await cursor.fetchone()
        if row is None:
            raise ShopClosed
        yield conn, row["business_date"]
