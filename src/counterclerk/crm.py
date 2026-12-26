"""Keeps the CRM like the shop. The shop's own tables say what should be there."""

import logging
from typing import Any, Literal
from uuid import UUID

from psycopg.types.json import Jsonb
from pydantic import BaseModel

from counterclerk.db import Conn, Pool, ShopClosed, in_shop
from counterclerk.hubspot import HubSpot
from counterclerk.rounds import NotNow, Refused, Rounds, Unreachable
from counterclerk.rules import dollars

log = logging.getLogger(__name__)

EVERY_SECONDS = 5


class Filed(BaseModel):
    """One record of this conversation in the CRM, and whether it got there."""

    kind: Literal["contact", "deal"]
    reference: str | None
    state: Literal["waiting", "sent", "refused"]
    problem: str | None
    """What it is waiting for, when it is not just its turn, or why it was refused."""


class Crm:
    """The database is the queue: a record that is not there as the shop has it now is sent."""

    def __init__(self, pool: Pool, hubspot: HubSpot) -> None:
        self._pool = pool
        self._hubspot = hubspot
        self._rounds = Rounds(EVERY_SECONDS, self.deliver)
        self._out: str | None = None
        """Why the last round stopped, if it did."""

    async def run(self) -> None:
        await self._rounds.run()

    async def close(self) -> None:
        await self._hubspot.close()

    async def deliver(self) -> None:
        async with self._pool.connection() as conn:
            cursor = await conn.execute("select * from shop.crm_due()")
            due = await cursor.fetchall()
        for record in due:
            try:
                await self._send(record["workspace_id"], record["kind"], record["id"])
            except ShopClosed:
                continue
            except Unreachable as error:
                self._out = str(error)
                raise
            self._out = None

    async def _send(self, workspace: UUID, kind: str, number: int) -> None:
        """If this stops halfway, all of it is sent again, and none of it can be there twice."""
        async with in_shop(self._pool, workspace) as (conn, _):
            await conn.execute(
                "insert into shop.crm_records (workspace_id, kind, id) values (%s, %s, %s)"
                " on conflict do nothing",
                (workspace, kind, number),
            )
            cursor = await conn.execute(
                """
                select r.crm_id, r.sent, w.wanted, c.crm_id as contact
                from shop.crm_records r
                join shop.crm_wanted w using (workspace_id, kind, id)
                left join shop.crm_records c on c.workspace_id = r.workspace_id
                  and c.kind = 'contact' and c.id = (w.wanted ->> 'contact')::int
                where r.kind = %s and r.id = %s for update of r skip locked
                """,
                (kind, number),
            )
            row = await cursor.fetchone()
            if row is None:
                return
            wanted = row["wanted"]
            try:
                if kind == "contact":
                    crm_id = await self._hubspot.save_contact(_contact(wanted))
                else:
                    now, before = _deal(number, wanted), _deal(number, row["sent"])
                    crm_id = await self._hubspot.save_deal(
                        f"{workspace.hex}-SL-{number}",
                        # What did not change here may have been changed there.
                        {k: v for k, v in now.items() if v != before.get(k)},
                        row["contact"],
                        new=row["crm_id"] is None,
                    )
            except (NotNow, Refused) as error:
                log.warning("%s %s of shop %s: %s", kind, number, workspace, error)
                refused = isinstance(error, Refused)
                await conn.execute(
                    "update shop.crm_records set tried = %s, refused = %s, problem = %s,"
                    " again_at = now() + %s::interval where kind = %s and id = %s",
                    (
                        Jsonb(wanted),
                        refused,
                        str(error),
                        "1 day" if refused else "1 minute",
                        kind,
                        number,
                    ),
                )
                return
            await conn.execute(
                "update shop.crm_records set crm_id = %s, sent = %s, tried = null,"
                " again_at = null, problem = null where kind = %s and id = %s",
                (crm_id, Jsonb(wanted), kind, number),
            )

    async def filed(self, conn: Conn, conversation: UUID) -> list[Filed]:
        """What this conversation puts in the CRM: the customer, and the sale if there is one."""
        cursor = await conn.execute(
            """
            select w.kind, case when w.kind = 'deal' then 'SL-' || w.id end as reference,
              case when r.sent is not distinct from w.wanted then 'sent'
                when r.refused and r.tried is not distinct from w.wanted then 'refused'
                else 'waiting' end as state,
              case when r.tried is not distinct from w.wanted then r.problem end as problem
            from shop.conversations c
            left join shop.sales s on s.workspace_id = c.workspace_id and s.conversation_id = c.id
            join shop.crm_wanted w on w.workspace_id = c.workspace_id
              and w.id = case w.kind when 'contact' then c.customer_id else s.ref end
            left join shop.crm_records r
              on r.workspace_id = w.workspace_id and r.kind = w.kind and r.id = w.id
            where c.id = %s order by w.kind
            """,
            (conversation,),
        )
        records = [Filed(**row) for row in await cursor.fetchall()]
        for record in records:
            if record.state == "waiting" and not record.problem:
                held = record.kind == "deal" and records[0].state == "refused"
                record.problem = "needs the contact" if held else self._out
        return records


def _contact(wanted: dict[str, Any]) -> dict[str, str]:
    first, _, last = wanted["name"].rpartition(" ")
    whole = {
        "email": wanted["email"],
        "firstname": first or last,
        "lastname": last if first else "",
        "city": wanted["city"],
    }
    return {name: value for name, value in whole.items() if value}


def _deal(number: int, wanted: dict[str, Any] | None) -> dict[str, str]:
    if wanted is None:
        return {}
    cents = wanted["budget_cents"]
    said = [f"Wants it for: {wanted['use']}"]
    if wanted["item"]:
        said.append(f"Asked about: {wanted['item']}")
    if cents:
        said.append(f"Budget: {dollars(cents)}")
    whole = {"dealname": f"{wanted['name']}, SL-{number}", "description": "\n".join(said)}
    if cents:
        whole["amount"] = f"{cents / 100:.2f}"
    return whole
