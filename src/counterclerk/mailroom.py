"""Emails in and out. What comes in is a customer talking, and what the shop says goes out."""

import asyncio
import logging
import re
from datetime import timedelta
from email import policy, utils
from email.headerregistry import Address
from email.message import EmailMessage
from typing import NamedTuple, Self
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from psycopg import errors
from psycopg_pool import PoolTimeout
from pydantic import BaseModel, model_validator

from counterclerk import letter, transcript
from counterclerk.db import Conn, Pool, ShopClosed, in_shop
from counterclerk.identity import Identity
from counterclerk.mailbox import (
    PORTS,
    Arrived,
    NotNow,
    Post,
    Refused,
    Unreachable,
    is_address,
)
from counterclerk.worker import Worker

log = logging.getLogger(__name__)

SHOP = "Pennywhistle Sewing"
# From one customer, before a person has a look. Two machines that answer each other get here in
# minutes, and nobody else does.
EMAILS_AN_HOUR = 10
AFTER_TROUBLE_SECONDS = 30
NOBODY = "nobody"
CUT = "\n\n[The rest of this email is not shown.]"
DEMO = re.compile(r"[^+]+\+([0-9a-f]{32})@.+")
NOT_THE_EMAILS_FAULT = (errors.OperationalError, PoolTimeout, Unreachable)


class MailSettings(BaseModel):
    address: str
    password: str
    imap: str
    smtp: str
    checked_by: str
    """The name our own mail server signs its Authentication-Results with. "nobody" has to be said
    out loud, and is for the demo, where nobody outside can reach the mail server."""
    shop: UUID | None = None
    """The shop this mailbox belongs to. Empty in the demo, where every visitor has a shop and an
    address of its own: counter+<shop>@..."""
    every_seconds: float = 2

    @model_validator(mode="after")
    def _makes_sense(self) -> Self:
        if not is_address(self.address):
            raise ValueError("MAIL_ADDRESS must be a plain address, in small letters")
        if {urlsplit(self.imap).scheme, urlsplit(self.smtp).scheme} - PORTS.keys():
            raise ValueError(f"MAIL_IMAP and MAIL_SMTP start with one of {', '.join(PORTS)}")
        if (self.shop is None) != (self.checked_by == NOBODY):
            raise ValueError(
                "MAIL_CHECKED_BY is the name of the mail server that checks senders for MAIL_SHOP,"
                " or 'nobody' in a demo without one"
            )
        plain = {urlsplit(self.imap).scheme, urlsplit(self.smtp).scheme} & {"imap", "smtp"}
        if self.shop and plain:
            raise ValueError("a mailbox of a real shop is only read and used over TLS")
        return self


class _Customer(NamedTuple):
    id: int
    name: str
    email: str


class _SeenBefore(Exception):
    """It is filed already. Leaving the transaction this way undoes the rest of it."""


class Mailroom:
    """The database is the queue here too: what is not marked as sent is sent on the next round."""

    def __init__(self, pool: Pool, worker: Worker, settings: MailSettings, post: Post) -> None:
        self._pool = pool
        self._worker = worker
        self._settings = settings
        self._post = post
        self._nudge = asyncio.Event()

    @property
    def demo(self) -> bool:
        return self._settings.shop is None

    def address_of(self, workspace: UUID) -> str:
        if self._settings.shop:
            return self._settings.address
        name, _, domain = self._settings.address.partition("@")
        return f"{name}+{workspace.hex}@{domain}"

    def look_now(self) -> None:
        self._nudge.set()

    async def run(self) -> None:
        while True:
            self._nudge.clear()
            wait = self._settings.every_seconds
            for step in (self.collect, self.deliver):
                try:
                    await step()
                except (*NOT_THE_EMAILS_FAULT, NotNow) as error:
                    log.warning("%s: %s", step.__name__, error)
                    wait = AFTER_TROUBLE_SECONDS
                except Exception:
                    log.exception("%s failed", step.__name__)
                    wait = AFTER_TROUBLE_SECONDS
            try:
                async with asyncio.timeout(wait):
                    await self._nudge.wait()
            except TimeoutError:
                pass

    # In.

    async def collect(self) -> None:
        """Read what came since the last time. Where that was is in the database: a mark in the
        mailbox would be lost as soon as a person opened the email first."""
        validity, upcoming = await asyncio.to_thread(self._post.state)
        async with self._pool.connection() as conn:
            # A new mailbox is read from now on, not from its beginning. If the numbers started
            # over, so does the reading: an email filed before is recognised by its Message-ID.
            cursor = await conn.execute(
                """
                insert into mail.mailboxes as m (address, uidvalidity, last_uid)
                values (%s, %s, %s)
                on conflict (address) do update set uidvalidity = excluded.uidvalidity,
                  last_uid = case when m.uidvalidity = excluded.uidvalidity
                    and m.last_uid <= excluded.last_uid then m.last_uid else 0 end
                returning since, last_uid
                """,
                (self._settings.address, validity, upcoming - 1),
            )
            row = await cursor.fetchone()
        if row is None:
            raise LookupError(self._settings.address)
        since, last = row["since"] - timedelta(minutes=1), row["last_uid"]
        day = (since - timedelta(days=1)).date()  # The server's midnight may not be ours.
        while batch := await asyncio.to_thread(self._post.after, last, day):
            for email in batch:
                if email.at >= since and not await self._take(email):
                    await asyncio.to_thread(self._post.star, email.uid)
                last = email.uid
                async with self._pool.connection() as conn:
                    await conn.execute(
                        "update mail.mailboxes set last_uid = %s where address = %s",
                        (last, self._settings.address),
                    )

    async def _take(self, email: Arrived) -> bool:
        """File one email. False leaves it, with a star, to the people who read the mailbox."""
        try:
            return await self._file(email.raw)
        except NOT_THE_EMAILS_FAULT:
            raise
        except _SeenBefore:
            return True
        except ShopClosed:
            if self.demo:
                return True  # That visitor's copy is gone, and nobody is waiting for an answer.
            raise
        except Exception:
            # One email that cannot be read must not keep the ones behind it waiting.
            log.exception("email %s could not be filed", email.uid)
            return False

    async def _file(self, raw: bytes) -> bool:
        email = await asyncio.to_thread(letter.read, raw, self._settings.checked_by)
        workspace = self._shop_of(email.recipients)
        if workspace is None:
            return False
        if email.came_back:
            await self._came_back(workspace, email.came_back)
            return True
        if email.automatic or email.sender == self.address_of(workspace):
            return True
        proven = self.demo or email.verified
        async with in_shop(self._pool, workspace) as (conn, _):
            cursor = await conn.execute(
                "select id, name, email from shop.customers where lower(email) = %s",
                (email.sender,),
            )
            row = await cursor.fetchone()
            if row is None:
                return False
            customer = _Customer(**row)
            conversation = await self._thread(conn, customer, email.answers)
            text = email.whole if conversation is None else email.new
            if conversation is None:
                conversation = uuid4()
                await conn.execute(
                    "insert into shop.conversations"
                    " (workspace_id, id, customer_id, channel, subject)"
                    " values (%s, %s, %s, 'email', %s)",
                    (workspace, conversation, customer.id, email.subject),
                )
            cursor = await conn.execute(
                "insert into shop.emails (workspace_id, message_id, conversation_id, state)"
                " values (%s, %s, %s, %s) on conflict do nothing",
                (workspace, email.name, conversation, "received" if proven else "unproven"),
            )
            if cursor.rowcount != 1:
                raise _SeenBefore
            if len(text) > letter.MOST_CHARACTERS:
                text = text[: letter.MOST_CHARACTERS - len(CUT)] + CUT
            seq = await transcript.add(conn, conversation, "customer", customer.name, text)
            await conn.execute(
                "update shop.messages set email_id = %s where conversation_id = %s and seq = %s",
                (email.name, conversation, seq),
            )
            if not proven:
                await transcript.hand_over(
                    conn,
                    conversation,
                    f"Nothing proves that this email came from {customer.email}. Be sure who it is "
                    "before you share or change anything.",
                )
            elif await self._too_many(conn, customer):
                await transcript.hand_over(
                    conn,
                    conversation,
                    f"More than {EMAILS_AN_HOUR} emails in an hour. It may be a machine.",
                )
        self._worker.answer(Identity(workspace, customer.id, conversation))
        return True

    def _shop_of(self, recipients: list[str]) -> UUID | None:
        if self._settings.shop:
            return self._settings.shop
        tags = {t[1] for a in recipients if (t := DEMO.fullmatch(a))}
        return UUID(tags.pop()) if len(tags) == 1 else None

    async def _thread(self, conn: Conn, customer: _Customer, names: list[str]) -> UUID | None:
        """The open conversation this answers, held until the end of the transaction."""
        cursor = await conn.execute(
            """
            select c.id from shop.emails e join shop.conversations c
              on c.workspace_id = e.workspace_id and c.id = e.conversation_id
            where e.message_id = any(%s) and c.customer_id = %s
            order by e.created_at desc limit 1
            """,
            (names, customer.id),
        )
        row = await cursor.fetchone()
        if row is None or await transcript.lock(conn, row["id"]) == "closed":
            return None
        return UUID(str(row["id"]))

    async def _too_many(self, conn: Conn, customer: _Customer) -> bool:
        cursor = await conn.execute(
            "select count(*) as n from shop.emails e join shop.conversations c"
            " on c.workspace_id = e.workspace_id and c.id = e.conversation_id"
            " where c.customer_id = %s and e.state = 'received'"
            " and e.created_at > now() - interval '1 hour'",
            (customer.id,),
        )
        row = await cursor.fetchone()
        return row is not None and row["n"] > EMAILS_AN_HOUR

    async def _came_back(self, workspace: UUID, names: list[str]) -> None:
        async with in_shop(self._pool, workspace) as (conn, _):
            cursor = await conn.execute(
                "update shop.emails set state = 'refused'"
                " where message_id = any(%s) and state in ('ready', 'sent')"
                " returning conversation_id",
                (names,),
            )
            for row in await cursor.fetchall():
                await transcript.hand_over(
                    conn, row["conversation_id"], "An email to this customer came back undelivered."
                )

    # Out.

    async def deliver(self) -> None:
        async with self._pool.connection() as conn:
            cursor = await conn.execute("select * from shop.unsent_emails()")
            waiting = await cursor.fetchall()
        later = None
        for row in waiting:
            try:
                await self._make_ready(row["workspace_id"], row["conversation_id"])
                while await self._send_one(row["workspace_id"], row["conversation_id"]):
                    pass
            except ShopClosed:
                continue
            except NotNow as reason:
                later = reason  # One full mailbox does not keep everybody else waiting.
        if later:
            raise later

    async def _make_ready(self, workspace: UUID, conversation: UUID) -> None:
        """Put what the shop said since the last email into one email, and give it its name.

        The name is stored before anything is sent. If we stop in between, the same email goes out
        again under the same name: the customer may see it twice, and never not at all.
        """
        name = f"<{uuid4().hex}@{self._settings.address.partition('@')[2]}>"
        async with in_shop(self._pool, workspace) as (conn, _):
            await transcript.lock(conn, conversation)
            await conn.execute(
                "insert into shop.emails (workspace_id, message_id, conversation_id, state)"
                " select %(shop)s, %(name)s, %(id)s, 'ready' where exists ("
                "  select from shop.messages where conversation_id = %(id)s"
                "  and author <> 'customer' and email_id is null)",
                {"shop": workspace, "name": name, "id": conversation},
            )
            await conn.execute(
                "update shop.messages set email_id = %s where conversation_id = %s"
                " and author <> 'customer' and email_id is null",
                (name, conversation),
            )

    async def _send_one(self, workspace: UUID, conversation: UUID) -> bool:
        async with in_shop(self._pool, workspace) as (conn, _):
            cursor = await conn.execute(
                "select message_id, created_at < now() - interval '1 day' as old"
                " from shop.emails where conversation_id = %s and state = 'ready'"
                " order by created_at limit 1 for update skip locked",
                (conversation,),
            )
            row = await cursor.fetchone()
            if row is None:
                return False
            state, name = "sent", row["message_id"]
            try:
                message, to = await self._compose(conn, workspace, conversation, name)
                sender = self.address_of(workspace)
                await asyncio.to_thread(self._post.send, message, sender, to)
            except NOT_THE_EMAILS_FAULT:
                raise
            except Exception as error:
                if isinstance(error, NotNow) and not row["old"]:
                    raise
                if not isinstance(error, Refused | NotNow):
                    log.exception("an email could not be written")
                state = "refused"
                await transcript.hand_over(
                    conn, conversation, "The mail server would not take an email to this customer."
                )
            await conn.execute(
                "update shop.emails set state = %s where message_id = %s", (state, name)
            )
            return True

    async def _compose(
        self, conn: Conn, workspace: UUID, conversation: UUID, name: str
    ) -> tuple[EmailMessage, str]:
        """Always to the address on file, whatever the customer's email said to answer to."""
        cursor = await conn.execute(
            "select c.subject, k.name, k.email from shop.conversations c join shop.customers k"
            " on k.workspace_id = c.workspace_id and k.id = c.customer_id where c.id = %s",
            (conversation,),
        )
        about = await cursor.fetchone()
        if about is None:
            raise LookupError(conversation)
        cursor = await conn.execute(
            "select author, author_name, body, sources from shop.messages"
            " where conversation_id = %s and email_id = %s order by seq",
            (conversation, name),
        )
        said = await cursor.fetchall()
        cursor = await conn.execute(
            "select e.message_id, e.state from shop.emails e where e.conversation_id = %(id)s"
            " and e.created_at < (select created_at from shop.emails where message_id = %(name)s)"
            " and e.state in ('received', 'unproven', 'sent') order by e.created_at",
            {"id": conversation, "name": name},
        )
        before = await cursor.fetchall()
        message = EmailMessage(policy=policy.SMTP)
        message["Subject"] = f"Re: {about['subject']}"
        message["From"] = Address(SHOP, addr_spec=self.address_of(workspace))
        message["To"] = Address(about["name"], addr_spec=about["email"])
        message["Date"] = utils.localtime()
        message["Message-ID"] = name
        names = [e["message_id"] for e in before]
        message["In-Reply-To"] = [e["message_id"] for e in before if e["state"] != "sent"][-1]
        message["References"] = " ".join(names[:1] + names[1:][-9:])
        if all(m["author"] != "person" for m in said):
            message["Auto-Submitted"] = "auto-replied"
        message.set_content(_body(said))
        return message, about["email"]

    # The other side of the demo.

    async def write_as(
        self, workspace: UUID, customer: int, subject: str, text: str, answering: UUID | None
    ) -> None:
        """What the customer's own mail program does, down to the quote at the end."""
        async with in_shop(self._pool, workspace) as (conn, _):
            cursor = await conn.execute(
                "select id, name, email from shop.customers where id = %s", (customer,)
            )
            row = await cursor.fetchone()
            if row is None:
                raise LookupError(customer)
            who = _Customer(**row)
            cursor = await conn.execute(
                "select m.body, m.created_at as at, e.message_id, c.subject from shop.messages m"
                " join shop.emails e on e.workspace_id = m.workspace_id"
                "  and e.message_id = m.email_id"
                " join shop.conversations c on c.workspace_id = m.workspace_id"
                "  and c.id = m.conversation_id"
                " where c.id = %s and c.customer_id = %s and e.state in ('received', 'sent')"
                " order by m.seq desc limit 1",
                (answering, customer),
            )
            last = await cursor.fetchone()
        if answering and last is None:
            raise LookupError(answering)
        message = EmailMessage(policy=policy.SMTP)
        message["From"] = Address(who.name, addr_spec=who.email)
        message["To"] = Address(SHOP, addr_spec=self.address_of(workspace))
        message["Date"] = utils.localtime()
        message["Message-ID"] = f"<{uuid4().hex}@{who.email.partition('@')[2]}>"
        message["Subject"] = f"Re: {last['subject']}" if last else subject
        if last:
            message["In-Reply-To"] = message["References"] = last["message_id"]
            quoted = "\n".join(f"> {line}".rstrip() for line in last["body"].splitlines())
            text += f"\n\nOn {last['at']:%a, %d %b %Y at %H:%M}, {SHOP} wrote:\n\n{quoted}"
        message.set_content(text)
        # To the one mailbox the demo has. Which shop it is for is in the "To" line.
        await asyncio.to_thread(self._post.send, message, who.email, self._settings.address)
        self.look_now()


def _body(said: list[dict[str, object]]) -> str:
    name = str(said[-1]["author_name"])
    parts = [str(m["body"]) for m in said]
    # The model is told not to sign, and now and then it does.
    while (cut := parts[-1].rstrip().rpartition("\n"))[2].strip() in (name, SHOP) and cut[0]:
        parts[-1] = cut[0].rstrip()
    pages = dict.fromkeys(
        f"- {source.heading} ({source.page})"
        for m in said
        for source in map(transcript.Source.model_validate, m["sources"])  # type: ignore[call-overload]
    )
    if pages:
        parts.append("From the manual:\n" + "\n".join(pages))
    parts.append(f"--\n{SHOP}" if name == SHOP else f"--\n{name}\n{SHOP}")
    return "\n\n".join(parts) + "\n"
