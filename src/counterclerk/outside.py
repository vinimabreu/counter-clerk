"""Enquiries that a workflow somewhere else brings in, and what the shop says to them.

The workflow talks to whoever wrote. The shop only ever talks to the workflow, at the one
address in its settings: nothing that comes in can say where an answer goes.
"""

import hmac
from typing import Annotated, Any, Literal, NamedTuple, Self
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx2
from pydantic import BaseModel, StringConstraints, model_validator

from counterclerk import transcript
from counterclerk.db import Conn, Pool, ShopClosed, in_shop
from counterclerk.identity import check_secret
from counterclerk.rounds import NotNow, Refused, Rounds, Unreachable

EVERY_SECONDS = 2
TIMEOUT = 20
TAKEN = {"taken": True}
"""What the workflow says once an answer is on its way to the customer, and not before."""

type Handle = Annotated[
    str, StringConstraints(min_length=1, max_length=200, pattern=r"^[\x21-\x7e]+$")
]


class OutsideSettings(BaseModel):
    key: str
    """What the workflow has to show."""
    url: str
    """Where it listens for answers."""
    url_key: str
    """What the shop shows it there."""
    form: str = ""
    """Where it listens for the form on the demo's own page. Empty: the page has none."""

    @model_validator(mode="after")
    def _makes_sense(self) -> Self:
        check_secret(self.key)
        check_secret(self.url_key)
        if self.key == self.url_key:
            raise ValueError("OUTSIDE_KEY and OUTSIDE_URL_KEY open different doors")
        for name, address in (("OUTSIDE_URL", self.url), ("OUTSIDE_FORM", self.form or self.url)):
            parts = urlsplit(address)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise ValueError(f"{name} is a whole address, with http:// or https://")
        return self


class Enquiry(BaseModel):
    """One message. The workflow names it, and the enquiry it is part of."""

    enquiry: Handle
    message: Handle
    """The same one again changes nothing, so the workflow is free to try again."""
    name: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=60,
            pattern=r"^[^\x00-\x1f\x7f-\x9f\u2028\u2029]*$",
        ),
    ]
    email: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            to_lower=True,
            max_length=200,
            pattern=r"^[^\s@<>,;:\"()\[\]\\]+@[^\s@<>,;:\"()\[\]\\]+\.[^\s@<>,;:\"()\[\]\\]+$",
        ),
    ]
    text: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=4000, pattern=r"^[^\x00]*$"
        ),
    ]


class Sale(BaseModel):
    reference: str
    intended_use: str
    budget_usd: float | None
    item: str | None


class Answer(BaseModel):
    """What the workflow is told, once for each thing the shop says."""

    id: str
    """The same one again is the same answer again."""
    enquiry: str
    conversation: UUID
    name: str
    email: str
    said_by: Literal["agent", "person", "shop"]
    signed: str
    text: str
    pages: list[str]
    """The manual pages it rests on."""
    state: transcript.State
    sale: Sale | None


class Taken(NamedTuple):
    conversation: UUID
    customer: int
    state: transcript.State
    new: bool


class Outside:
    """The messages are the queue: what the workflow was not told yet, it is told next round."""

    def __init__(
        self,
        pool: Pool,
        settings: OutsideSettings,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._pool = pool
        self._settings = settings
        self._http = httpx2.AsyncClient(
            headers={"authorization": f"Bearer {settings.url_key}"},
            timeout=TIMEOUT,
            transport=transport,
        )
        self._rounds = Rounds(EVERY_SECONDS, self.deliver)

    async def run(self) -> None:
        await self._rounds.run()

    async def close(self) -> None:
        await self._http.aclose()

    def knows(self, header: str | None) -> bool:
        return hmac.compare_digest((header or "").encode(), f"Bearer {self._settings.key}".encode())

    async def fill_in(self, shop: UUID, enquiry: Enquiry) -> Any:
        """Stands in for the form on the shop's website, which knows only the workflow."""
        try:
            reply = await self._http.post(
                self._settings.form, json={"shop": str(shop), **enquiry.model_dump()}
            )
            return reply.json()
        except (httpx2.TransportError, ValueError) as error:
            raise Unreachable(f"the workflow: {error or type(error).__name__}") from error

    async def deliver(self) -> None:
        async with self._pool.connection() as conn:
            cursor = await conn.execute("select * from shop.untold_enquiries()")
            waiting = await cursor.fetchall()
        later = None
        for row in waiting:
            try:
                while await self._tell_one(row["workspace_id"], row["conversation_id"]):
                    pass
            except ShopClosed:
                continue
            except NotNow as reason:
                later = reason  # The next ones in this enquiry wait for it. The others do not.
        if later:
            raise later

    async def _tell_one(self, workspace: UUID, conversation: UUID) -> bool:
        """Nothing is held while the workflow takes its time: the customer may be writing again. If
        this stops in between, it hears the same answer twice, under the same name."""
        async with in_shop(self._pool, workspace) as (conn, _):
            cursor = await conn.execute(
                "select seq, created_at < now() - interval '1 day' as old from shop.messages"
                " where conversation_id = %s and author <> 'customer' and told is null"
                " order by seq limit 1",
                (conversation,),
            )
            row = await cursor.fetchone()
            if row is None:
                return False
            answer = await _answer(conn, conversation, row["seq"])
        told = "sent"
        try:
            await self._post(answer)
        except (NotNow, Refused) as error:
            if isinstance(error, NotNow) and not row["old"]:
                raise
            told = "refused"
        async with in_shop(self._pool, workspace) as (conn, _):
            await transcript.lock(conn, conversation)
            await conn.execute(
                "update shop.messages set told = %s"
                " where conversation_id = %s and seq = %s and told is null",
                (told, conversation, row["seq"]),
            )
            if told == "refused":
                await transcript.hand_over(
                    conn, conversation, "An answer to this customer could not be passed on."
                )
        return True

    async def _post(self, answer: Answer) -> None:
        try:
            reply = await self._http.post(self._settings.url, json=answer.model_dump(mode="json"))
        except httpx2.TransportError as error:
            raise Unreachable(f"the workflow: {error or type(error).__name__}") from error
        said = f"the workflow answered {reply.status_code}"
        if reply.status_code in (400, 413, 422):
            raise Refused(said)
        if reply.status_code >= 500:
            raise NotNow(said)
        # n8n says 200 to everything while it starts, so only the workflow's own word counts.
        # Without it nobody listens, or not to this shop, and the next answer would hear the same.
        if "application/json" not in reply.headers.get("content-type", "") or reply.json() != TAKEN:
            raise Unreachable(f"{said}, and not that it took it")


async def take(conn: Conn, workspace: UUID, enquiry: Enquiry) -> Taken:
    """File one message. The caller's transaction covers all of it."""
    # One at a time in a shop, so that the same message twice at once is still the same one twice.
    await conn.execute("select pg_advisory_xact_lock(hashtextextended(%s, 6))", (str(workspace),))
    cursor = await conn.execute(
        "select c.id, c.customer_id, c.state, exists (select from shop.messages m"
        "  where m.workspace_id = c.workspace_id and m.conversation_id = c.id"
        "  and m.outside_id = %s) as had"
        " from shop.conversations c where c.enquiry = %s for update",
        (enquiry.message, enquiry.enquiry),
    )
    if (row := await cursor.fetchone()) and row["had"]:
        return Taken(row["id"], row["customer_id"], row["state"], new=False)
    if row:
        conversation, customer = row["id"], row["customer_id"]
    else:
        conversation, customer = uuid4(), await _customer(conn, workspace, enquiry)
        await conn.execute(
            "insert into shop.conversations (workspace_id, id, customer_id, channel, enquiry)"
            " values (%s, %s, %s, 'n8n', %s)",
            (workspace, conversation, customer, enquiry.enquiry),
        )
    seq = await transcript.add(conn, conversation, "customer", enquiry.name, enquiry.text)
    await conn.execute(
        "update shop.messages set outside_id = %s where conversation_id = %s and seq = %s",
        (enquiry.message, conversation, seq),
    )
    if row and row["state"] == "closed":
        await conn.execute(
            "update shop.conversations set state = 'needs_person', handoff_summary ="
            " 'The customer wrote again after this was closed.' where id = %s",
            (conversation,),
        )
    elif not row and await _has_something_here(conn, customer):
        await transcript.hand_over(
            conn,
            conversation,
            f"Somebody filled in a form as {enquiry.email}, and nothing proves that it was them. "
            "Be sure who it is before you share or change anything.",
        )
    state = await transcript.lock(conn, conversation)
    if state is None:
        raise LookupError(conversation)
    return Taken(conversation, customer, state, new=True)


async def _customer(conn: Conn, workspace: UUID, enquiry: Enquiry) -> int:
    cursor = await conn.execute(
        "select id from shop.customers where lower(email) = %s", (enquiry.email,)
    )
    if row := await cursor.fetchone():
        return int(row["id"])
    cursor = await conn.execute(
        "insert into shop.customers (workspace_id, id, name, email, city, self_named)"
        " select %s, coalesce(max(id), 0) + 1, %s, %s, '', true from shop.customers returning id",
        (workspace, enquiry.name, enquiry.email),
    )
    [row] = await cursor.fetchall()
    return int(row["id"])


async def _has_something_here(conn: Conn, customer: int) -> bool:
    """Whether there is anything of this customer's that somebody else should not hear about."""
    cursor = await conn.execute(
        "select exists (select from shop.orders where customer_id = %(id)s)"
        " or exists (select from shop.bookings where customer_id = %(id)s) as has",
        {"id": customer},
    )
    [row] = await cursor.fetchall()
    return bool(row["has"])


async def _answer(conn: Conn, conversation: UUID, seq: int) -> Answer:
    cursor = await conn.execute(
        """
        select c.enquiry, c.state, k.name, k.email, m.author, m.author_name, m.body, m.sources,
          s.ref, s.intended_use, s.budget_cents, p.name as item
        from shop.messages m
        join shop.conversations c on c.workspace_id = m.workspace_id and c.id = m.conversation_id
        join shop.customers k on k.workspace_id = c.workspace_id and k.id = c.customer_id
        left join shop.sales s on s.workspace_id = c.workspace_id and s.conversation_id = c.id
        left join shop.products p on p.workspace_id = s.workspace_id and p.sku = s.sku
        where c.id = %s and m.seq = %s
        """,
        (conversation, seq),
    )
    [row] = await cursor.fetchall()
    sources: list[dict[str, Any]] = row["sources"]
    cents = row["budget_cents"]
    return Answer(
        id=f"{conversation}:{seq}",
        enquiry=row["enquiry"],
        conversation=conversation,
        name=row["name"],
        email=row["email"],
        said_by=row["author"],
        signed=row["author_name"],
        text=row["body"],
        pages=[f"{s['heading']} ({s['page']})" for s in sources],
        state=row["state"],
        sale=Sale(
            reference=f"SL-{row['ref']}",
            intended_use=row["intended_use"],
            budget_usd=cents / 100 if cents else None,
            item=row["item"],
        )
        if row["ref"]
        else None,
    )
