"""The HTTP side: a visitor gets a shop of their own and plays both sides of the counter."""

import asyncio
import hashlib
import hmac
import json
import os
import pathlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from ipaddress import IPv6Address, ip_address, ip_network
from typing import Annotated, Any, Literal, LiteralString
from uuid import UUID, uuid4

import httpx2
import jwt
from fastapi import Cookie, Depends, FastAPI, Header, HTTPException, Path, Response
from fastapi import Request as HttpRequest
from fastapi.responses import JSONResponse, PlainTextResponse
from psycopg import errors
from pydantic import BaseModel, StringConstraints, ValidationError

from counterclerk import cited, crm, outside, transcript
from counterclerk.agent import Agent
from counterclerk.db import Conn, ShopClosed, in_shop, make_pool
from counterclerk.desk import (
    Decision,
    Desk,
    NotPending,
    NotYours,
    Payments,
    Queue,
    Request,
    SandboxPayments,
)
from counterclerk.hubspot import HubSpot
from counterclerk.identity import Identity, check_secret
from counterclerk.mailbox import Mailbox, Post
from counterclerk.mailroom import Mailroom, MailSettings
from counterclerk.model import Claude, Model
from counterclerk.outside import Outside, OutsideSettings
from counterclerk.panel import ApiIsNotKept, Panel
from counterclerk.recorded import Recordings
from counterclerk.rounds import NotNow, Refused, Unreachable
from counterclerk.rules import dollars
from counterclerk.spend import Meter
from counterclerk.worker import Worker

VISIT = timedelta(hours=24)
MESSAGES_PER_VISIT = 30
# What stops one visit from filling the disk. Nobody using the panel gets near these.
CONVERSATIONS_PER_VISIT = 60
ANSWERS_PER_VISIT = 100
SHOPS_AT_ONCE = 2000
# From one address in one day. Later ones open too, but their assistant answers from recordings:
# the people in one office share an address, and none of them should find the door closed.
LIVE_SHOPS_PER_ADDRESS = 3
AUDIENCE = "counter-clerk-visit"
NO_FORM = "The form is not answering. Try again in a moment."
PANEL = pathlib.Path(__file__).parents[2] / "web" / "dist"

Text = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=1000, pattern=r"^[^\x00]*$"),
]
MailText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=4000, pattern=r"^[^\x00]*$"),
]
Subject = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=120,
        pattern=r"^[^\x00-\x1f\x7f-\x9f\u2028\u2029]*$",
    ),
]
Name = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=40, pattern=r"^[^\x00\n]*$"),
]


class Settings(BaseModel):
    database_url: str
    session_secret: str
    tools_url: str
    tools_secret: str
    model_id: str
    day_usd: float
    month_usd: float
    secure_cookie: bool = True
    address_header: str = ""
    """The header the shop's proxy writes the visitor's address in. Empty: no limit by address."""
    mail: MailSettings | None = None
    outside: OutsideSettings | None = None
    hubspot_key: str = ""
    """Empty: nothing leaves the shop for a CRM."""


class ShopOrder(BaseModel):
    number: int
    status: str
    items: str
    total: str


class ShopCustomer(BaseModel):
    id: int
    name: str
    email: str
    city: str
    """Empty for somebody who only filled in a form."""
    orders: list[ShopOrder]


class NewConversation(BaseModel):
    customer_id: int


class Opened(BaseModel):
    id: UUID


class Said(BaseModel):
    text: Text


class Mailed(BaseModel):
    """An email from a customer: a new one with a subject, or an answer to a conversation."""

    customer_id: int
    subject: Subject = "No subject"
    text: MailText
    answering: UUID | None = None


class PersonSaid(BaseModel):
    name: Name
    text: Text


class Enquired(BaseModel):
    """Where an enquiry from outside went, whether it is new or was sent again."""

    conversation: UUID
    state: transcript.State
    """With "needs_person" nobody has answered, and the workflow may want to say so."""


class Decided(BaseModel):
    decision: Decision
    by: Name
    note: Text | None = None


class Line(BaseModel):
    seq: int
    author: transcript.Author
    name: str
    body: str
    sources: list[transcript.Source]
    recorded: bool
    delivery: Literal["received", "unproven", "waiting", "sent", "refused"] | None
    """Where the email that carries it is, or what the workflow made of it. Empty in a chat."""
    at: datetime


class Step(BaseModel):
    at: datetime
    tool: str
    arguments: dict[str, Any]
    code: str | None
    message: str | None


class Conversation(BaseModel):
    id: UUID
    customer: ShopCustomer
    channel: transcript.Channel
    subject: str | None
    enquiry: str | None
    """What the workflow calls it, when it came through one."""
    state: transcript.State
    summary: str | None
    working: bool
    messages: list[Line]
    steps: list[Step]
    requests: list[Request]
    crm: list[crm.Filed]
    """What of it is in the CRM, when there is one."""
    cost_usd: float


def create_app(
    settings: Settings,
    *,
    model: Model,
    payments: Payments | None = None,
    post: Post | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
    recordings: Recordings | None = None,
    panel: pathlib.Path = PANEL,
    sweep: bool = True,
) -> FastAPI:
    check_secret(settings.session_secret)
    pool = make_pool(settings.database_url)
    desk = Desk(pool, payments or SandboxPayments(pool))
    meter = Meter(pool, day_usd=settings.day_usd, month_usd=settings.month_usd)
    recordings = recordings or Recordings.load()
    agent = Agent(
        pool,
        model=model,
        model_id=settings.model_id,
        meter=meter,
        recordings=recordings,
        tools_url=settings.tools_url,
        tools_secret=settings.tools_secret,
    )
    worker = Worker(pool, agent, desk)
    mailroom = None
    if mail := settings.mail:
        post = post or Mailbox(mail.address, mail.password, mail.imap, mail.smtp)
        mailroom = Mailroom(pool, worker, mail, post)
    door = Outside(pool, settings.outside, transport) if settings.outside else None
    has_form = bool(settings.outside and settings.outside.form)
    hubspot = HubSpot(settings.hubspot_key, transport) if settings.hubspot_key else None
    records = crm.Crm(pool, hubspot) if hubspot else None
    others = [other for other in (mailroom, door, records) if other]

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with pool:
            running = [asyncio.create_task(o.run()) for o in (worker, *others)] if sweep else []
            yield
            for task in running:
                task.cancel()
            await worker.stop()
            for client in (door, records):
                if client:
                    await client.close()

    app = FastAPI(title="counter-clerk", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.worker = worker
    app.state.mailroom = mailroom
    app.state.door = door
    app.state.records = records
    app.add_middleware(ApiIsNotKept)

    def visiting(visit: Annotated[str | None, Cookie()] = None) -> UUID:
        try:
            claims = jwt.decode(
                visit or "",
                settings.session_secret,
                algorithms=["HS256"],
                audience=AUDIENCE,
                options={"require": ["aud", "sub", "exp"]},
            )
            return UUID(claims["sub"])
        except (jwt.InvalidTokenError, ValueError) as error:
            raise HTTPException(401, "Open a shop first.") from error

    type Visit = Annotated[UUID, Depends(visiting)]
    type Ref = Annotated[int, Path(ge=1, le=2_000_000_000)]

    @app.exception_handler(ShopClosed)
    async def closed(_: HttpRequest, __: ShopClosed) -> Response:
        return JSONResponse({"detail": "This copy of the shop has closed."}, 410)

    @app.exception_handler(NotPending)
    async def decided_already(_: HttpRequest, __: NotPending) -> Response:
        return JSONResponse({"detail": "That request is not waiting for a decision."}, 409)

    @app.exception_handler(NotYours)
    async def not_yours(_: HttpRequest, __: NotYours) -> Response:
        return JSONResponse({"detail": "That conversation is not open for this."}, 409)

    @app.exception_handler(errors.ConfigurationLimitExceeded)
    async def full(_: HttpRequest, __: errors.ConfigurationLimitExceeded) -> Response:
        return JSONResponse({"detail": "Too many shops are open. Try again later."}, 503)

    @app.get("/health")
    async def health() -> dict[str, bool]:
        async with pool.connection() as conn:
            await conn.execute("select 1")
        return {"ok": True}

    @app.post("/api/visits", status_code=201)
    async def open_shop(request: HttpRequest, response: Response) -> dict[str, bool]:
        workspace = uuid4()
        visitor = _visitor(request, settings)
        async with pool.connection() as conn:
            await conn.execute(
                "select shop.open_copy(%s, %s, %s, %s, %s)",
                (workspace, VISIT, visitor, LIVE_SHOPS_PER_ADDRESS, SHOPS_AT_ONCE),
            )
        claims = {"aud": AUDIENCE, "sub": str(workspace), "exp": datetime.now(UTC) + VISIT}
        response.set_cookie(
            "visit",
            jwt.encode(claims, settings.session_secret, algorithm="HS256"),
            max_age=int(VISIT.total_seconds()),
            httponly=True,
            samesite="strict",
            secure=settings.secure_cookie,
        )
        return {"ok": True}

    @app.get("/api/shop")
    async def customers(visit: Visit) -> list[ShopCustomer]:
        async with in_shop(pool, visit) as (conn, _):
            return await _customers(conn, "not k.self_named")

    @app.post("/api/conversations", status_code=201)
    async def start(visit: Visit, new: NewConversation) -> Opened:
        opened = Opened(id=uuid4())
        async with in_shop(pool, visit) as (conn, _):
            await _count(conn, "conversation", CONVERSATIONS_PER_VISIT)
            cursor = await conn.execute(
                "insert into shop.conversations (workspace_id, id, customer_id, channel)"
                " select workspace_id, %s, id, 'chat' from shop.customers where id = %s",
                (opened.id, new.customer_id),
            )
            if cursor.rowcount != 1:
                raise HTTPException(404, "No such customer.")
        return opened

    @app.post("/api/conversations/{conversation}/messages", status_code=202)
    async def customer_says(visit: Visit, conversation: UUID, said: Said) -> dict[str, int]:
        async with in_shop(pool, visit) as (conn, _):
            state = await transcript.lock(conn, conversation)
            if state is None:
                raise HTTPException(404, "No such conversation.")
            if state == "closed":
                raise NotYours
            await _count(conn, "message", MESSAGES_PER_VISIT)
            cursor = await conn.execute(
                "select c.customer_id, c.channel, k.name"
                " from shop.conversations c join shop.customers k"
                " on k.workspace_id = c.workspace_id and k.id = c.customer_id where c.id = %s",
                (conversation,),
            )
            row = await cursor.fetchone()
            if row is None:
                raise HTTPException(404, "No such conversation.")
            if row["channel"] != "chat":
                raise NotYours
            seq = await transcript.add(conn, conversation, "customer", row["name"], said.text)
        worker.answer(Identity(visit, row["customer_id"], conversation))
        return {"seq": seq}

    if mailroom and mailroom.demo:

        @app.post("/api/mail", status_code=202)
        async def customer_mails(visit: Visit, mailed: Mailed) -> dict[str, bool]:
            """Stands in for the customer's mail program. Only the demo has it."""
            async with in_shop(pool, visit) as (conn, _):
                await _count(conn, "message", MESSAGES_PER_VISIT)
            try:
                await mailroom.write_as(
                    visit, mailed.customer_id, mailed.subject, mailed.text, mailed.answering
                )
            except LookupError as error:
                raise HTTPException(404, "No such customer or conversation.") from error
            except (Unreachable, NotNow, Refused) as error:
                raise HTTPException(503, "The mail server is not answering.") from error
            return {"ok": True}

    if door:

        @app.post("/api/shops/{shop}/enquiries", status_code=202)
        async def enquire(
            shop: UUID, enquiry: outside.Enquiry, authorization: Annotated[str, Header()] = ""
        ) -> Enquired:
            """For the workflow, which has a key and no visit."""
            if not door.knows(authorization):
                raise HTTPException(401, "That key is not the shop's.")
            async with in_shop(pool, shop) as (conn, _):
                taken = await outside.take(conn, shop, enquiry)
                if taken.new:
                    await _count(conn, "message", MESSAGES_PER_VISIT)
            worker.answer(Identity(shop, taken.customer, taken.conversation))
            return Enquired(conversation=taken.conversation, state=taken.state)

    if door and has_form:

        @app.post("/api/form", status_code=202)
        async def fill_in(visit: Visit, filled: outside.Enquiry) -> Enquired:
            """Stands in for the form on the shop's website. Only the demo has it."""
            async with in_shop(pool, visit) as (conn, _):
                await _count(conn, "message", MESSAGES_PER_VISIT, by=0)
            try:
                return Enquired.model_validate(await door.fill_in(visit, filled))
            except (Unreachable, ValidationError) as error:
                raise HTTPException(503, NO_FORM) from error

    @app.get("/api/conversations/{conversation}")
    async def read(visit: Visit, conversation: UUID) -> Conversation:
        async with in_shop(pool, visit) as (conn, _):
            cursor = await conn.execute(
                "select customer_id, channel, subject, enquiry, state,"
                " turn_id is not null as working,"
                " handoff_summary as summary, spend.of_conversation(id) as micros"
                " from shop.conversations where id = %s",
                (conversation,),
            )
            about = await cursor.fetchone()
            if about is None:
                raise HTTPException(404, "No such conversation.")
            cursor = await conn.execute(
                "select m.seq, m.author, m.author_name as name, m.body, m.sources, m.recorded,"
                " case when c.channel = 'email' then"
                "  case when e.state is null or e.state = 'ready' then 'waiting' else e.state end"
                " when c.enquiry is not null then case when m.author = 'customer' then 'received'"
                "  else coalesce(m.told, 'waiting') end"
                " end as delivery, m.created_at as at"
                " from shop.messages m join shop.conversations c"
                " on c.workspace_id = m.workspace_id and c.id = m.conversation_id"
                " left join shop.emails e"
                " on e.workspace_id = m.workspace_id and e.message_id = m.email_id"
                " where c.id = %s order by m.seq",
                (conversation,),
            )
            lines = [Line(**r) for r in await cursor.fetchall()]
            cursor = await conn.execute(
                "select content, created_at from shop.turns"
                " where conversation_id = %s and role <> 'system'"
                " order by seq",
                (conversation,),
            )
            turns = [(r["created_at"], json.loads(r["content"])) for r in await cursor.fetchall()]
            [customer] = await _customers(conn, "k.id = %s", about["customer_id"])
            requests = await desk.requests_in(conn, conversation)
            in_crm = await records.filed(conn, conversation) if records else []
        return Conversation(
            id=conversation,
            customer=customer,
            channel=about["channel"],
            subject=about["subject"],
            enquiry=about["enquiry"],
            summary=about["summary"],
            requests=requests,
            crm=in_crm,
            state=about["state"],
            working=about["working"],
            messages=lines,
            steps=_steps(turns),
            cost_usd=about["micros"] / 1_000_000,
        )

    @app.get("/api/desk")
    async def queue(visit: Visit) -> Queue:
        live = await meter.has_room(visit)
        address = mailroom.address_of(visit) if mailroom else None
        return await desk.queue(
            visit, None if live else recordings.questions, address, form=has_form
        )

    @app.post("/api/desk/requests/{ref}")
    async def decide(visit: Visit, ref: Ref, decided: Decided) -> dict[str, bool]:
        await desk.decide(visit, ref, decided.decision, decided.by, decided.note)
        if decided.decision == "approve":
            worker.carry_out(visit, ref)
        return {"ok": True}

    @app.post("/api/desk/conversations/{conversation}/take")
    async def take(visit: Visit, conversation: UUID) -> dict[str, bool]:
        await desk.take(visit, conversation)
        return {"ok": True}

    @app.post("/api/desk/conversations/{conversation}/messages")
    async def person_says(visit: Visit, conversation: UUID, said: PersonSaid) -> dict[str, bool]:
        async with in_shop(pool, visit) as (conn, _):
            await _count(conn, "answer", ANSWERS_PER_VISIT)
        await desk.say(visit, conversation, said.name, said.text)
        return {"ok": True}

    @app.post("/api/desk/conversations/{conversation}/close")
    async def close(visit: Visit, conversation: UUID) -> dict[str, bool]:
        await desk.close(visit, conversation)
        return {"ok": True}

    # Last, so that it only gets what nothing above answers.
    if (panel / "index.html").is_file():
        app.mount("/", Panel(directory=panel, html=True))
    else:

        @app.get("/", include_in_schema=False)
        async def not_built() -> Response:
            return PlainTextResponse("The panel is not built: npm run build, in web/.\n", 503)

    return app


def _visitor(request: HttpRequest, settings: Settings) -> str | None:
    """Which of today's visitors this is, as a code that cannot be turned back into an address."""
    if not settings.address_header:
        return None
    address = ip_address(request.headers[settings.address_header])
    if isinstance(address, IPv6Address):
        # One connection is handed a whole /64, so anything narrower would be easy to walk around.
        address = address.ipv4_mapped or ip_network((address, 64), strict=False).network_address
    said = f"{datetime.now(UTC):%F} {address}"
    return hmac.new(settings.session_secret.encode(), said.encode(), hashlib.sha256).hexdigest()


async def _count(conn: Conn, what: str, most: int, *, by: int = 1) -> None:
    cursor = await conn.execute(
        "update shop.counters set value = value + %s where name = %s and value < %s"
        " returning value",
        (by, what, most),
    )
    if await cursor.fetchone() is None:
        raise HTTPException(429, f"This visit had its {most} {what}s.")


async def _customers(conn: Conn, where: LiteralString, *args: object) -> list[ShopCustomer]:
    cursor = await conn.execute(
        f"""
        select k.id, k.name, k.email, k.city, o.id as number, o.status,
          string_agg(p.name, ', ' order by l.line_no) as items, sum(l.total_cents)::int as cents
        from shop.customers k
        left join shop.orders o on o.workspace_id = k.workspace_id and o.customer_id = k.id
        left join shop.order_lines l on l.workspace_id = o.workspace_id and l.order_id = o.id
        left join shop.products p on p.workspace_id = l.workspace_id and p.sku = l.sku
        where {where}
        group by k.id, k.name, k.email, k.city, o.id, o.status order by k.id, o.id
        """,  # noqa: S608 (constants from this file)
        args,
    )
    found: dict[int, ShopCustomer] = {}
    for r in await cursor.fetchall():
        customer = found.setdefault(
            r["id"],
            ShopCustomer(id=r["id"], name=r["name"], email=r["email"], city=r["city"], orders=[]),
        )
        if r["number"]:
            customer.orders.append(
                ShopOrder(
                    number=r["number"],
                    status=r["status"],
                    items=r["items"],
                    total=dollars(r["cents"]),
                )
            )
    return list(found.values())


def _steps(turns: list[tuple[datetime, list[dict[str, Any]]]]) -> list[Step]:
    """What the agent looked up and did, paired with what came back."""
    results = {
        b["tool_use_id"]: b["content"]
        for _, turn in turns
        for b in turn
        if b["type"] == "tool_result"
    }
    steps = []
    for at, block in ((at, b) for at, turn in turns for b in turn if b["type"] == "tool_use"):
        outcome = cited.outcome(results.get(block["id"], "{}"))
        steps.append(
            Step(
                at=at,
                tool=block["name"],
                arguments=block["input"],
                code=outcome.get("code"),
                message=outcome.get("message"),
            )
        )
    return steps


def from_env() -> FastAPI:
    env = os.environ
    settings = Settings(
        database_url=env["APP_DATABASE_URL"],
        session_secret=env["SESSION_SECRET"],
        tools_url=env["TOOLS_URL"],
        tools_secret=env["TOOLS_TOKEN_SECRET"],
        model_id=env["AGENT_MODEL"],
        day_usd=float(env["SPEND_CAP_DAY_USD"]),
        month_usd=float(env["SPEND_CAP_MONTH_USD"]),
        secure_cookie=env.get("INSECURE_COOKIE") != "1",
        address_header=env.get("VISITOR_ADDRESS_HEADER", ""),
        mail=MailSettings(
            address=env["MAIL_ADDRESS"],
            password=env["MAIL_PASSWORD"],
            imap=env["MAIL_IMAP"],
            smtp=env["MAIL_SMTP"],
            shop=UUID(env["MAIL_SHOP"]) if env.get("MAIL_SHOP") else None,
            checked_by=env["MAIL_CHECKED_BY"],
            every_seconds=float(env.get("MAIL_EVERY_SECONDS") or 2),
        )
        if env.get("MAIL_ADDRESS")
        else None,
        outside=OutsideSettings(
            key=env["OUTSIDE_KEY"],
            url=env["OUTSIDE_URL"],
            url_key=env["OUTSIDE_URL_KEY"],
            form=env.get("OUTSIDE_FORM", ""),
        )
        if env.get("OUTSIDE_URL")
        else None,
        hubspot_key=env.get("HUBSPOT_KEY", ""),
    )
    return create_app(
        settings,
        model=Claude(env["ANTHROPIC_API_KEY"]),
        panel=pathlib.Path(env.get("COUNTER_PANEL_DIR", PANEL)),
    )
