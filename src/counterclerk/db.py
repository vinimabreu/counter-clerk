"""Connections, and the one way to open a transaction inside a shop."""

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import date
from uuid import UUID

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
async def in_shop(
    pool: Pool, workspace: UUID, customer: int | None = None, conversation: UUID | None = None
) -> AsyncIterator[tuple[Conn, date]]:
    """One transaction inside one shop. Yields the connection and the shop's own "today".

    The settings are local to the transaction, so a pooled connection never carries them over.
    """
    async with pool.connection() as conn:
        await conn.execute(
            "select set_config('app.workspace_id', %s, true),"
            " set_config('app.customer_id', %s, true),"
            " set_config('app.conversation_id', %s, true)",
            (str(workspace), str(customer or ""), str(conversation or "")),
        )
        cursor = await conn.execute(
            "select business_date from shop.workspaces where expires_at > now()"
        )
        row = await cursor.fetchone()
        if row is None:
            raise ShopClosed
        yield conn, row["business_date"]


def on_behalf_of(pool: Pool, who: Identity) -> AbstractAsyncContextManager[tuple[Conn, date]]:
    """The same, for one customer in one conversation. The tools role sees nothing wider."""
    return in_shop(pool, who.workspace, who.customer, who.conversation)
