"""The messages people read. Every writer locks the conversation first, so their order is real."""

from typing import Literal
from uuid import UUID

from counterclerk.db import Conn

type Author = Literal["customer", "agent", "person", "shop"]
type State = Literal["agent", "needs_person", "person", "closed"]


async def lock(conn: Conn, conversation: UUID) -> State | None:
    cursor = await conn.execute(
        "select state from shop.conversations where id = %s for update", (conversation,)
    )
    row = await cursor.fetchone()
    return row["state"] if row else None


async def add(conn: Conn, conversation: UUID, author: Author, name: str, body: str) -> int:
    """The caller holds the lock."""
    cursor = await conn.execute(
        """
        insert into shop.messages (workspace_id, conversation_id, seq, author, author_name, body)
        select shop.current_workspace(), %(id)s,
          coalesce((select max(seq) from shop.messages where conversation_id = %(id)s), 0) + 1,
          %(author)s, %(name)s, %(body)s
        returning seq
        """,
        {"id": conversation, "author": author, "name": name, "body": body},
    )
    row = await cursor.fetchone()
    if row is None:
        raise LookupError(conversation)
    return int(row["seq"])


async def say_for_the_shop(conn: Conn, conversation: UUID, body: str) -> None:
    await add(conn, conversation, "shop", "Pennywhistle Sewing", body)
