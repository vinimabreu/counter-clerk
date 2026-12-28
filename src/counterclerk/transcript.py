"""The messages people read. Every writer locks the conversation first, so their order is real."""

import json
from collections.abc import Sequence
from typing import Literal, TypedDict
from uuid import UUID

from pydantic import BaseModel

from counterclerk.db import Conn

type Author = Literal["customer", "agent", "person", "shop"]
type Channel = Literal["chat", "email", "n8n"]
type State = Literal["agent", "needs_person", "person", "closed"]


class Look(TypedDict):
    """A lookup the agent's loop makes in the model's name. Only a tool that reads belongs here, and
    this type is all that checks it. Code fills it in, never what a person typed."""

    name: Literal["find_order"]
    input: dict[str, int]


def at_order(number: int) -> Look:
    return {"name": "find_order", "input": {"order_number": number}}


class Source(BaseModel):
    """A manual page an answer rests on, with the paragraphs it was taken from."""

    page: str
    heading: str
    quotes: list[str]


async def lock(conn: Conn, conversation: UUID) -> State | None:
    cursor = await conn.execute(
        "select state from shop.conversations where id = %s for update", (conversation,)
    )
    row = await cursor.fetchone()
    return row["state"] if row else None


async def hand_over(conn: Conn, conversation: UUID, why: str) -> None:
    """Stop the assistant, if it has the conversation, and ask for a person."""
    await conn.execute(
        "update shop.conversations set state = 'needs_person', handoff_summary = %s,"
        " turn_id = null, turn_until = null where id = %s and state = 'agent'",
        (why, conversation),
    )


async def add(
    conn: Conn,
    conversation: UUID,
    author: Author,
    name: str,
    body: str,
    sources: Sequence[Source] = (),
    recorded: bool = False,
    look: Sequence[Look] | None = None,
) -> int:
    """The caller holds the lock."""
    cursor = await conn.execute(
        """
        insert into shop.messages
          (workspace_id, conversation_id, seq, author, author_name, body, sources, recorded,
           look)
        select shop.current_workspace(), %(id)s,
          coalesce((select max(seq) from shop.messages where conversation_id = %(id)s), 0) + 1,
          %(author)s, %(name)s, %(body)s, %(sources)s::jsonb, %(recorded)s,
          %(look)s::jsonb
        returning seq
        """,
        {
            "id": conversation,
            "author": author,
            "name": name,
            "body": body,
            "sources": json.dumps([s.model_dump() for s in sources]),
            "recorded": recorded,
            "look": None if look is None else json.dumps(look),
        },
    )
    row = await cursor.fetchone()
    if row is None:
        raise LookupError(conversation)
    return int(row["seq"])


async def say_for_the_shop(
    conn: Conn, conversation: UUID, body: str, *, look: Sequence[Look]
) -> None:
    """`look` is where the news can be seen. Told only in words, the model may answer from an older
    lookup and take the news back. It has no default, so that nobody forgets: [] says there is
    nothing to look up."""
    await add(conn, conversation, "shop", "Pennywhistle Sewing", body, look=look)
