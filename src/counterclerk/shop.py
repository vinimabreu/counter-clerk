"""What the counter can do. Each function is one transaction on behalf of one customer.

A refusal is a normal answer: the caller gets a code, a sentence it can repeat to the customer, and
whether a person at the shop could still help.
"""

from dataclasses import fields
from datetime import date
from typing import Literal

from psycopg.rows import DictRow
from pydantic import BaseModel, Field

from counterclerk import rules
from counterclerk.db import Conn, Pool, on_behalf_of
from counterclerk.identity import Identity
from counterclerk.rules import Item, OrderLine, Refusal, dollars

type Kind = Literal["refund", "exchange"]


class Outcome(BaseModel):
    ok: bool
    code: str
    message: str
    a_person_can_help: bool = Field(
        default=False, description="True when hand_to_person is the right next step."
    )


class Request(BaseModel):
    reference: str
    kind: Kind
    status: Literal["pending", "approved", "rejected", "executed", "failed"]
    amount: str
    note: str | None = Field(default=None, description="What the person who decided it wrote.")


class OrderItem(BaseModel):
    sku: str
    name: str
    quantity: int
    total: str
    can_be_returned: bool
    return_note: str
    request: Request | None = None


class Order(BaseModel):
    number: int
    status: Literal["processing", "shipped", "delivered", "cancelled"]
    placed_on: date
    delivered_on: date | None
    carrier: str | None
    tracking: str | None
    items: list[OrderItem]


class OrderOutcome(Outcome):
    order: Order | None = None


class StockItem(BaseModel):
    sku: str
    name: str
    price: str
    in_stock: int
    final_sale: bool


class StockOutcome(Outcome):
    items: list[StockItem] = []


class Slot(BaseModel):
    slot_id: int
    day: date
    weekday: str
    time: str


class SlotsOutcome(Outcome):
    slots: list[Slot] = []


class BookingOutcome(Outcome):
    reference: str | None = None
    slot: Slot | None = None


class RequestOutcome(Outcome):
    request: Request | None = None


class SaleOutcome(Outcome):
    reference: str | None = None


def refused(refusal: Refusal) -> dict[str, object]:
    return {
        "ok": False,
        "code": refusal.code,
        "message": refusal.message,
        "a_person_can_help": refusal.person,
    }


NOT_FOUND = "No order with that number for this customer."
HANDED_OVER = Refusal(
    "with_a_person",
    "This conversation is with the shop's team now. Leave it to them.",
    person=False,
)


async def hold_conversation(conn: Conn) -> bool:
    """Lock this conversation for a write. False once it is out of the agent's hands.

    Somebody taking over waits for this transaction or makes it find nothing: the row-level policy
    only shows an "agent" conversation to a lock.
    """
    cursor = await conn.execute(
        "select 1 from shop.conversations"
        " where id = shop.current_conversation() and state = 'agent' for update"
    )
    return await cursor.fetchone() is not None


async def _next_ref(conn: Conn, counter: str) -> int:
    cursor = await conn.execute(
        "update shop.counters set value = value + 1 where name = %s returning value", (counter,)
    )
    row = await cursor.fetchone()
    if row is None:
        raise LookupError(counter)
    return int(row["value"])


async def _lines(conn: Conn, order_number: int) -> list[DictRow]:
    cursor = await conn.execute(
        """
        select o.id as order_id, o.status, o.placed_on, o.delivered_on, o.carrier, o.tracking,
               l.line_no, l.sku, p.name, l.qty, l.unit_cents, l.total_cents, p.final_sale,
               a.ref, a.kind, a.status as request_status, a.decision_note
        from shop.orders o
        join shop.order_lines l on l.workspace_id = o.workspace_id and l.order_id = o.id
        join shop.products p on p.workspace_id = l.workspace_id and p.sku = l.sku
        left join lateral (
          select * from shop.actions a
          where a.workspace_id = l.workspace_id and a.order_id = l.order_id
            and a.line_no = l.line_no
          order by a.ref desc limit 1
        ) a on true
        where o.id = %s
        order by l.line_no
        """,
        (order_number,),
    )
    return await cursor.fetchall()


def _line(row: DictRow) -> OrderLine:
    return OrderLine(**{field.name: row[field.name] for field in fields(OrderLine)})


def _request(row: DictRow) -> Request | None:
    if row["ref"] is None:
        return None
    return Request(
        reference=f"RF-{row['ref']}",
        kind=row["kind"],
        status=row["request_status"],
        amount=dollars(row["total_cents"]),
        note=row["decision_note"],
    )


def _item(row: DictRow, today: date) -> OrderItem:
    line, request = _line(row), _request(row)
    refusal = rules.check_return(line, today)
    if request:
        note = f"There is already a request on this item: {request.reference}, {request.status}."
    elif refusal:
        note = refusal.message
    else:
        note = "Can be sent back. A person approves the refund or exchange."
    return OrderItem(
        sku=line.sku,
        name=line.name,
        quantity=row["qty"],
        total=dollars(line.total_cents),
        can_be_returned=refusal is None and request is None,
        return_note=note,
        request=request,
    )


async def find_order(pool: Pool, who: Identity, order_number: int) -> OrderOutcome:
    async with on_behalf_of(pool, who) as (conn, today):
        rows = await _lines(conn, order_number)
    if not rows:
        return OrderOutcome(ok=False, code="not_found", message=NOT_FOUND)
    first = rows[0]
    order = Order(
        number=order_number,
        status=first["status"],
        placed_on=first["placed_on"],
        delivered_on=first["delivered_on"],
        carrier=first["carrier"],
        tracking=first["tracking"],
        items=[_item(row, today) for row in rows],
    )
    return OrderOutcome(ok=True, code="found", message=f"Order {order_number}.", order=order)


async def check_stock(pool: Pool, who: Identity, query: str) -> StockOutcome:
    words = [w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") for w in query.split()]
    async with on_behalf_of(pool, who) as (conn, _):
        cursor = await conn.execute(
            """
            select sku, name, price_cents, stock, final_sale from shop.products
            where (sku || ' ' || name) ilike all(%s) order by sku limit 8
            """,
            ([f"%{w}%" for w in words[:8]],),
        )
        rows = await cursor.fetchall() if words else []
    items = [
        StockItem(
            sku=r["sku"],
            name=r["name"],
            price=dollars(r["price_cents"]),
            in_stock=r["stock"],
            final_sale=r["final_sale"],
        )
        for r in rows
    ]
    if not items:
        return StockOutcome(
            ok=False,
            code="no_match",
            message="Nothing in the shop matches all of those words. Try fewer.",
        )
    return StockOutcome(ok=True, code="found", message=f"{len(items)} item(s).", items=items)


def _slot(row: DictRow) -> Slot:
    day = row["day"]
    return Slot(
        slot_id=row["id"], day=day, weekday=f"{day:%A}", time=row["start_time"].strftime("%H:%M")
    )


async def list_service_slots(
    pool: Pool, who: Identity, from_day: date | None = None
) -> SlotsOutcome:
    async with on_behalf_of(pool, who) as (conn, today):
        cursor = await conn.execute(
            """
            select id, day, start_time from shop.service_slots
            where not taken and day > %s and day >= %s order by day, start_time limit 6
            """,
            (today, from_day or today),
        )
        slots = [_slot(r) for r in await cursor.fetchall()]
    if not slots:
        return SlotsOutcome(
            ok=False,
            code="no_slots",
            message="The bench has nothing free from that day on.",
            a_person_can_help=True,
        )
    return SlotsOutcome(ok=True, code="found", message=f"{len(slots)} free slot(s).", slots=slots)


async def book_service(
    pool: Pool, who: Identity, slot_id: int, machine: str, problem: str
) -> BookingOutcome:
    machine = " ".join(machine.split())
    async with on_behalf_of(pool, who) as (conn, today):
        if not await hold_conversation(conn):
            return BookingOutcome.model_validate(refused(HANDED_OVER))
        # Taken first for the same reason as in _ask: it puts this shop's bookings in a line.
        ref = await _next_ref(conn, "booking")
        cursor = await conn.execute(
            """
            select b.ref, s.id, s.day, s.start_time from shop.bookings b
            join shop.service_slots s on s.workspace_id = b.workspace_id and s.id = b.slot_id
            where b.status = 'booked' and lower(b.machine) = lower(%s)
            """,
            (machine,),
        )
        if existing := await cursor.fetchone():
            await conn.rollback()
            same = existing["id"] == slot_id
            slot = _slot(existing)
            return BookingOutcome(
                ok=same,
                code="already_booked",
                message=f"{machine} is already booked for {slot.weekday} {slot.day} at {slot.time}."
                + ("" if same else " Moving it takes a person."),
                a_person_can_help=not same,
                reference=f"WS-{existing['ref']}",
                slot=slot,
            )
        cursor = await conn.execute(
            """
            update shop.service_slots set taken = true
            where id = %s and not taken and day > %s returning id, day, start_time
            """,
            (slot_id, today),
        )
        taken = await cursor.fetchone()
        if taken is None:
            await conn.rollback()
            return BookingOutcome(
                ok=False,
                code="slot_gone",
                message="That slot is not free. List the slots again and offer another.",
            )
        await conn.execute(
            """
            insert into shop.bookings
              (workspace_id, ref, slot_id, customer_id, conversation_id, machine, problem)
            values (%s, %s, %s, %s, %s, %s, %s)
            """,
            (who.workspace, ref, slot_id, who.customer, who.conversation, machine, problem),
        )
    slot = _slot(taken)
    return BookingOutcome(
        ok=True,
        code="booked",
        message=f"{machine} is booked for {slot.weekday} {slot.day} at {slot.time}.",
        reference=f"WS-{ref}",
        slot=slot,
    )


async def _ask(
    pool: Pool,
    who: Identity,
    kind: Kind,
    order_number: int,
    sku: str,
    reason: str,
    replacement_sku: str | None,
) -> RequestOutcome:
    async with on_behalf_of(pool, who) as (conn, today):
        if not await hold_conversation(conn):
            return RequestOutcome.model_validate(refused(HANDED_OVER))
        # Every request in this shop takes this lock first, so the check below and the insert
        # cannot be split by another request for the same line.
        ref = await _next_ref(conn, "action")
        row = next((r for r in await _lines(conn, order_number) if r["sku"] == sku), None)
        if row is None:
            await conn.rollback()
            return RequestOutcome(
                ok=False,
                code="not_found",
                message="No such item on an order with that number for this customer.",
            )
        if existing := _request(row):
            await conn.rollback()
            return _already_there(existing, kind)

        line = _line(row)
        if kind == "refund":
            refusal = rules.check_return(line, today)
        else:
            replacement_sku = replacement_sku or line.sku
            refusal = rules.check_exchange(line, await _product(conn, replacement_sku), today)
        if refusal:
            await conn.rollback()
            return RequestOutcome.model_validate(refused(refusal))

        await conn.execute(
            """
            insert into shop.actions (workspace_id, ref, conversation_id, customer_id, kind,
              order_id, line_no, amount_cents, replacement_sku, reason)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                who.workspace,
                ref,
                who.conversation,
                who.customer,
                kind,
                order_number,
                row["line_no"],
                line.total_cents,
                replacement_sku,
                reason,
            ),
        )
    request = Request(
        reference=f"RF-{ref}", kind=kind, status="pending", amount=dollars(line.total_cents)
    )
    return RequestOutcome(
        ok=True,
        code="waiting_for_approval",
        message=f"The {kind} for {line.name} is in the queue. Nothing has been paid or sent yet: "
        "a person at the shop decides.",
        request=request,
    )


def _already_there(existing: Request, kind: Kind) -> RequestOutcome:
    if existing.status == "rejected":
        return RequestOutcome(
            ok=False,
            code="rejected_before",
            message=f"A person already turned down {existing.reference}"
            + (f": {existing.note}" if existing.note else "."),
            a_person_can_help=True,
            request=existing,
        )
    if existing.status == "failed":
        return RequestOutcome(
            ok=False,
            code="failed_before",
            message=f"{existing.reference} was approved but did not go through. "
            "A person has to look at it.",
            a_person_can_help=True,
            request=existing,
        )
    same = existing.kind == kind
    return RequestOutcome(
        ok=same,
        code="already_requested" if same else "other_request_open",
        message=f"There is already a {existing.kind} on this item: {existing.reference}, "
        f"{existing.status}. No second one was made.",
        a_person_can_help=not same,
        request=existing,
    )


async def _product(conn: Conn, sku: str) -> Item | None:
    cursor = await conn.execute(
        "select sku, name, price_cents, stock from shop.products where sku = %s", (sku,)
    )
    row = await cursor.fetchone()
    return Item(**row) if row else None


async def request_refund(
    pool: Pool, who: Identity, order_number: int, sku: str, reason: str
) -> RequestOutcome:
    return await _ask(pool, who, "refund", order_number, sku, reason, None)


async def request_exchange(
    pool: Pool,
    who: Identity,
    order_number: int,
    sku: str,
    reason: str,
    replacement_sku: str | None = None,
) -> RequestOutcome:
    return await _ask(pool, who, "exchange", order_number, sku, reason, replacement_sku)


async def open_sale(
    pool: Pool, who: Identity, intended_use: str, budget_usd: int | None, sku: str | None
) -> SaleOutcome:
    async with on_behalf_of(pool, who) as (conn, _):
        if not await hold_conversation(conn):
            return SaleOutcome.model_validate(refused(HANDED_OVER))
        if sku and await _product(conn, sku) is None:
            return SaleOutcome(
                ok=False, code="unknown_item", message="The shop has no item with that code."
            )
        budget = budget_usd * 100 if budget_usd else None
        cursor = await conn.execute(
            """
            update shop.sales set intended_use = %s, budget_cents = coalesce(%s, budget_cents),
              sku = coalesce(%s, sku)
            where conversation_id = shop.current_conversation() returning ref
            """,
            (intended_use, budget, sku),
        )
        if row := await cursor.fetchone():
            return SaleOutcome(
                ok=True,
                code="updated",
                message="The sales note for this conversation was updated.",
                reference=f"SL-{row['ref']}",
            )
        ref = await _next_ref(conn, "sale")
        await conn.execute(
            """
            insert into shop.sales
              (workspace_id, ref, conversation_id, customer_id, intended_use, budget_cents, sku)
            values (%s, %s, %s, %s, %s, %s, %s)
            """,
            (who.workspace, ref, who.conversation, who.customer, intended_use, budget, sku),
        )
    return SaleOutcome(
        ok=True,
        code="opened",
        message="The sales team has the customer's use and budget and will follow up.",
        reference=f"SL-{ref}",
    )


async def hand_to_person(pool: Pool, who: Identity, summary: str) -> Outcome:
    async with on_behalf_of(pool, who) as (conn, _):
        cursor = await conn.execute(
            """
            update shop.conversations set state = 'needs_person', handoff_summary = %s
            where id = shop.current_conversation() and state = 'agent'
            """,
            (summary,),
        )
        if cursor.rowcount == 0:
            return Outcome(
                ok=True,
                code="with_a_person",
                message="The team already has this conversation.",
            )
    return Outcome(
        ok=True,
        code="handed_over",
        message="The conversation is in the team's queue with your summary. A person will reply.",
    )
