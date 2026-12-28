"""The people side of the counter: decide requests, take conversations over, carry things out."""

import logging
from datetime import date, datetime
from typing import Literal, LiteralString, Protocol
from uuid import UUID

from psycopg.rows import DictRow
from pydantic import BaseModel

from counterclerk import transcript
from counterclerk.db import Conn, Pool, in_shop
from counterclerk.rules import RETURN_DAYS, dollars

log = logging.getLogger(__name__)

type Decision = Literal["approve", "reject"]


class Request(BaseModel):
    """A refund or exchange somebody asked for, with what a person needs to decide it."""

    ref: int
    kind: Literal["refund", "exchange"]
    status: Literal["pending", "approved", "rejected", "executed", "failed"]
    amount: str
    item: str
    replacement: str | None
    order_number: int
    delivered_on: date | None
    return_by: date | None
    customer: str
    reason: str
    conversation: UUID
    asked_at: datetime
    decided_by: str | None
    decision_note: str | None


class Talk(BaseModel):
    """One conversation in the list, with the last thing said in it."""

    conversation: UUID
    customer_id: int
    customer: str
    channel: transcript.Channel
    subject: str | None
    state: transcript.State
    working: bool
    summary: str | None
    last_by: transcript.Author | None
    last: str | None
    at: datetime


class Numbers(BaseModel):
    """What happened in this shop so far. Every one is counted from a stored fact."""

    conversations: int
    """Those where somebody has said something."""
    assistant_alone: int
    """Answered, with nobody from the shop involved and nothing asked of them."""
    refunded: str
    """Refunds a person approved and that were paid."""
    model_usd: float
    """What the model calls cost. A call that never reported back counts in full."""


class Queue(BaseModel):
    today: date
    recorded: list[str] | None
    """While the assistant cannot answer live, the questions it has a recording for."""
    mail: str | None
    """The address a customer can write to, when there is a mailbox."""
    form: bool
    """Whether the page has a form of the shop's website, which goes through a workflow."""
    numbers: Numbers
    requests: list[Request]
    conversations: list[Talk]


class NotPending(Exception):
    """Somebody already decided it, or there is no such request."""


class NotYours(Exception):
    """The conversation is not in a state where that can be done."""


class PaymentRefused(Exception):
    """The provider said no."""


class Payments(Protocol):
    async def refund(self, workspace: UUID, key: str, cents: int) -> None:
        """Pay once per key, however many times it is called."""


class SandboxPayments:
    """Writes the refund down instead of moving money."""

    def __init__(self, pool: Pool) -> None:
        self._pool = pool

    async def refund(self, workspace: UUID, key: str, cents: int) -> None:
        async with in_shop(self._pool, workspace) as (conn, _):
            await conn.execute(
                "insert into shop.payments (workspace_id, request_key, amount_cents)"
                " values (%s, %s, %s) on conflict do nothing",
                (workspace, key, cents),
            )


class Desk:
    def __init__(self, pool: Pool, payments: Payments) -> None:
        self._pool = pool
        self._payments = payments

    async def queue(
        self,
        workspace: UUID,
        recorded: list[str] | None = None,
        mail: str | None = None,
        *,
        form: bool = False,
    ) -> Queue:
        async with in_shop(self._pool, workspace) as (conn, today):
            requests = await _requests(conn, "a.status = 'pending'")
            cursor = await conn.execute(
                """
                select c.id as conversation, c.customer_id, k.name as customer, c.channel,
                  c.subject, c.state,
                  c.turn_id is not null as working, c.handoff_summary as summary,
                  m.author as last_by, m.body as last, coalesce(m.created_at, c.created_at) as at
                from shop.conversations c
                join shop.customers k on k.workspace_id = c.workspace_id and k.id = c.customer_id
                left join lateral (
                  select author, body, created_at from shop.messages
                  where workspace_id = c.workspace_id and conversation_id = c.id
                  order by seq desc limit 1) m on true
                order by at desc, c.id
                """
            )
            conversations = [Talk(**r) for r in await cursor.fetchall()]
            numbers = await _numbers(conn)
        return Queue(
            today=today,
            recorded=recorded,
            mail=mail,
            form=form,
            numbers=numbers,
            requests=requests,
            conversations=conversations,
        )

    async def requests_in(self, conn: Conn, conversation: UUID) -> list[Request]:
        return await _requests(conn, "a.conversation_id = %s", conversation)

    async def decide(
        self, workspace: UUID, ref: int, decision: Decision, by: str, note: str | None
    ) -> None:
        """Record one person's answer, once. Approval is carried out by `carry_out`."""
        async with in_shop(self._pool, workspace) as (conn, _):
            row = await self._request(conn, ref)
            if row is None:
                raise NotPending
            await transcript.lock(conn, row["conversation_id"])
            cursor = await conn.execute(
                """
                update shop.actions
                set status = %s, decided_by = %s, decision_note = %s, decided_at = now()
                where ref = %s and status = 'pending'
                """,
                ("approved" if decision == "approve" else "rejected", by, note, ref),
            )
            if cursor.rowcount != 1:
                raise NotPending
            if decision == "reject":
                await transcript.say_for_the_shop(
                    conn,
                    row["conversation_id"],
                    f"The shop looked at your {row['kind']} request RF-{ref} for {row['item']} and "
                    "turned it down.",
                    look=[transcript.at_order(row["order_id"])],
                )
                if note:
                    # In the name of who wrote it. What the shop says reaches the model as an
                    # instruction, and what somebody typed must not.
                    await transcript.add(conn, row["conversation_id"], "person", by, note)

    async def carry_out(self, workspace: UUID, ref: int) -> None:
        """Do what was approved. Safe to run again: money goes by key, stock with the status."""
        async with in_shop(self._pool, workspace) as (conn, _):
            row = await self._request(conn, ref)
        if row is None or row["status"] != "approved":
            return
        problem = None
        if row["kind"] == "refund":
            try:
                await self._payments.refund(workspace, f"RF-{ref}", row["amount_cents"])
            except PaymentRefused:
                problem = "the payment did not go through"
        async with in_shop(self._pool, workspace) as (conn, _):
            await transcript.lock(conn, row["conversation_id"])
            cursor = await conn.execute(
                "update shop.actions set status = 'executed', executed_at = now()"
                " where ref = %s and status = 'approved'",
                (ref,),
            )
            if cursor.rowcount != 1:
                return
            if row["kind"] == "exchange" and not await self._take_from_shelf(conn, row):
                problem = "the replacement is no longer in stock"
            if problem:
                await self._failed(conn, row, problem)
                return
            done = (
                f"{dollars(row['amount_cents'])} is on its way back to you"
                if row["kind"] == "refund"
                else f"{row['replacement']} is being packed for you"
            )
            await transcript.say_for_the_shop(
                conn,
                row["conversation_id"],
                f"Your {row['kind']} RF-{ref} for {row['item']} was approved: {done}.",
                look=[transcript.at_order(row["order_id"])],
            )

    async def take(self, workspace: UUID, conversation: UUID) -> None:
        """From here on the agent is silent, even if it was in the middle of an answer."""
        async with in_shop(self._pool, workspace) as (conn, _):
            cursor = await conn.execute(
                "update shop.conversations"
                " set state = 'person', turn_id = null, turn_until = null"
                " where id = %s and state in ('agent', 'needs_person')",
                (conversation,),
            )
            if cursor.rowcount != 1:
                raise NotYours

    async def say(self, workspace: UUID, conversation: UUID, name: str, body: str) -> None:
        async with in_shop(self._pool, workspace) as (conn, _):
            if await transcript.lock(conn, conversation) != "person":
                raise NotYours
            await transcript.add(conn, conversation, "person", name, body)

    async def close(self, workspace: UUID, conversation: UUID) -> None:
        async with in_shop(self._pool, workspace) as (conn, _):
            cursor = await conn.execute(
                "update shop.conversations set state = 'closed' where id = %s and state = 'person'",
                (conversation,),
            )
            if cursor.rowcount != 1:
                raise NotYours

    async def _request(self, conn: Conn, ref: int) -> DictRow | None:
        cursor = await conn.execute(
            """
            select a.*, l.qty, p.name as item, r.name as replacement
            from shop.actions a
            join shop.order_lines l using (workspace_id, order_id, line_no)
            join shop.products p on p.workspace_id = a.workspace_id and p.sku = l.sku
            left join shop.products r
              on r.workspace_id = a.workspace_id and r.sku = a.replacement_sku
            where a.ref = %s
            """,
            (ref,),
        )
        return await cursor.fetchone()

    async def _take_from_shelf(self, conn: Conn, row: DictRow) -> bool:
        cursor = await conn.execute(
            "update shop.products set stock = stock - %(qty)s"
            " where sku = %(sku)s and stock >= %(qty)s",
            {"qty": row["qty"], "sku": row["replacement_sku"]},
        )
        return cursor.rowcount == 1

    async def _failed(self, conn: Conn, row: DictRow, problem: str) -> None:
        reference = f"RF-{row['ref']}"
        await conn.execute(
            "update shop.actions set status = 'failed', executed_at = null where ref = %s",
            (row["ref"],),
        )
        await transcript.hand_over(
            conn, row["conversation_id"], f"{reference} was approved, but {problem}."
        )
        await transcript.say_for_the_shop(
            conn,
            row["conversation_id"],
            f"Your {row['kind']} {reference} was approved, but {problem}. "
            "A person at the shop is looking at it.",
            look=[transcript.at_order(row["order_id"])],
        )


async def _numbers(conn: Conn) -> Numbers:
    # Nothing puts a conversation back to 'agent', so that state means no person ever had it.
    cursor = await conn.execute(
        """
        select count(*) as conversations,
          count(*) filter (where c.state = 'agent' and c.turn_id is null and last.author = 'agent'
            and not exists (select from shop.actions a
              where a.workspace_id = c.workspace_id and a.conversation_id = c.id))
            as assistant_alone,
          (select coalesce(sum(amount_cents), 0) from shop.actions
            where kind = 'refund' and status = 'executed')::int as refunded,
          coalesce(sum(spend.of_conversation(c.id)), 0)::bigint as micros
        from shop.conversations c
        join lateral (
          select author from shop.messages
          where workspace_id = c.workspace_id and conversation_id = c.id
          order by seq desc limit 1) last on true
        """
    )
    row = await cursor.fetchone()
    if row is None:
        raise LookupError("an aggregate always has a row")
    return Numbers(
        conversations=row["conversations"],
        assistant_alone=row["assistant_alone"],
        refunded=dollars(row["refunded"]),
        model_usd=row["micros"] / 1_000_000,
    )


async def _requests(conn: Conn, where: LiteralString, *args: object) -> list[Request]:
    cursor = await conn.execute(
        f"""
        select a.ref, a.kind, a.status, a.amount_cents, p.name as item, r.name as replacement,
          a.order_id as order_number, o.delivered_on, o.delivered_on + {RETURN_DAYS} as return_by,
          k.name as customer, a.reason, a.conversation_id as conversation,
          a.created_at as asked_at, a.decided_by, a.decision_note
        from shop.actions a
        join shop.order_lines l using (workspace_id, order_id, line_no)
        join shop.orders o on o.workspace_id = a.workspace_id and o.id = a.order_id
        join shop.products p on p.workspace_id = a.workspace_id and p.sku = l.sku
        join shop.customers k on k.workspace_id = a.workspace_id and k.id = a.customer_id
        left join shop.products r on r.workspace_id = a.workspace_id and r.sku = a.replacement_sku
        where {where} order by a.ref
        """,  # noqa: S608 (constants from this file)
        args,
    )
    rows = await cursor.fetchall()
    return [Request(amount=dollars(r.pop("amount_cents")), **r) for r in rows]
