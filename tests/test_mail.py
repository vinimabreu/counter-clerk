"""A customer writes an email, and the counter answers it by email."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any
from uuid import UUID, uuid4

import pytest
from conftest import DANA, PRIYA, Database, Open
from fakes import REFUND, Postbox, Scripted, Visitor, calls, says
from psycopg import errors
from pydantic import ValidationError

from counterclerk import letter, mailroom, rounds
from counterclerk.db import ShopClosed
from counterclerk.mailroom import Mailroom, MailSettings
from counterclerk.rounds import NotNow, Refused, Unreachable

pytestmark = pytest.mark.anyio

COUNTER = "counter@pennywhistle.example"
SERVER = "mx.pennywhistle.example"
PLAIN = {
    "address": COUNTER,
    "password": "x",
    "imap": "imap://mail",
    "smtp": "smtp://mail",
    "checked_by": "nobody",
}
REAL = PLAIN | {"imap": "imaps://mail", "smtp": "smtps://mail", "checked_by": SERVER}


class Desk(Visitor):
    """A visitor with a mailbox."""

    post_box: Postbox

    @property
    def room(self) -> Mailroom:
        room: Mailroom = self.app.state.mailroom
        return room

    async def round(self) -> None:
        """What the running service does every two seconds."""
        await self.room.collect()
        await self.settle()
        await self.room.deliver()

    async def mail(self, text: str, **more: Any) -> int:
        status = await self.post("mail", **({"customer_id": DANA, "text": text} | more))
        await self.round()
        return status

    async def shop_address(self) -> str:
        return str((await self.desk())["mail"])

    async def talks(self) -> list[dict[str, Any]]:
        return list((await self.desk())["conversations"])

    async def only(self) -> dict[str, Any]:
        [talk] = await self.talks()
        return await self.read(UUID(talk["conversation"]))


type OpenMail = Callable[..., AbstractAsyncContextManager[Desk]]


@pytest.fixture
def mailed(database: Database, shop: Open) -> OpenMail:
    @asynccontextmanager
    async def open_it(
        model: Scripted, mail: dict[str, Any] = PLAIN, **settings: Any
    ) -> AsyncIterator[Desk]:
        # The mailroom serves every shop there is, so what other tests left must not be waiting.
        database.as_admin("delete from shop.conversations")
        database.as_admin("truncate mail.mailboxes")
        box = Postbox()
        async with shop(model, post=box, mail=mail, **settings) as visitor:
            visitor.__class__ = Desk
            assert isinstance(visitor, Desk)
            visitor.post_box = box
            await visitor.room.collect()  # The first look: from here on, emails are new.
            yield visitor

    return open_it


def an_email(to: str, text: str = "Where is my order?", **headers: str) -> bytes:
    message = EmailMessage()
    named = {
        "From": "Dana Whitlock <dana@whitlock.example.com>",
        "To": to,
        "Subject": "My order",
        "Message-ID": f"<{uuid4().hex}@whitlock.example.com>",
    }
    for name, value in (named | {k.replace("_", "-"): v for k, v in headers.items()}).items():
        message[name] = value
    message.set_content(text)
    return message.as_bytes()


async def test_an_email_is_answered_by_email(mailed: OpenMail) -> None:
    model = Scripted(says("It was delivered on Monday."), says("Yes, by the front door."))
    async with mailed(model) as shop:
        address = await shop.shop_address()
        assert await shop.mail("Where is my order?", subject="Order PW-1042") == 202
        talk = await shop.only()
        assert (talk["channel"], talk["subject"], talk["state"]) == (
            "email",
            "Order PW-1042",
            "agent",
        )
        assert [(m["author"], m["delivery"]) for m in talk["messages"]] == [
            ("customer", "received"),
            ("agent", "sent"),
        ]

        [(answer, sender, to)] = shop.post_box.sent
        [arrived] = shop.post_box.inbox
        question = letter.parse(arrived.raw)
        assert (sender, to) == (address, "dana@whitlock.example.com")
        assert answer["Subject"] == "Re: Order PW-1042"
        assert answer["To"] == "Dana Whitlock <dana@whitlock.example.com>"
        assert answer["From"] == f"Pennywhistle Sewing <{address}>"
        assert answer["In-Reply-To"] == answer["References"] == question["Message-ID"]
        assert answer["Auto-Submitted"] == "auto-replied"
        assert answer.get_content() == (
            "It was delivered on Monday.\n\n--\nCounter assistant\nPennywhistle Sewing\n"
        )

        # The subject reaches the model as something the customer wrote.
        asked = model.messages(0)
        assert asked[0]["content"][0]["text"] == "Subject: Order PW-1042\n\nWhere is my order?"
        assert "by email" in asked[1]["content"]
        assert "PW-1042" not in asked[1]["content"]

        # The answer comes back with a quote below it, and only the new words go in.
        assert await shop.mail("Did you leave it outside?", answering=talk["id"]) == 202
        reply = letter.parse(shop.post_box.inbox[-1].raw)
        assert reply["In-Reply-To"] == answer["Message-ID"]
        assert "> It was delivered on Monday." in reply.get_content()
        talk = await shop.only()
        assert [m["body"] for m in talk["messages"]] == [
            "Where is my order?",
            "It was delivered on Monday.",
            "Did you leave it outside?",
            "Yes, by the front door.",
        ]
        last = shop.post_box.sent[-1][0]
        assert last["In-Reply-To"] == reply["Message-ID"]
        assert str(last["References"]).split() == [
            question["Message-ID"],
            answer["Message-ID"],
            reply["Message-ID"],
        ]


async def test_what_people_decide_and_write_goes_out_too(mailed: OpenMail) -> None:
    model = Scripted(calls(REFUND), says("I have asked for it."))
    async with mailed(model) as shop:
        await shop.mail("The walking foot does not fit. Refund?", subject="Refund")
        [request] = (await shop.desk())["requests"]
        assert (
            await shop.post(f"desk/requests/{request['ref']}", decision="approve", by="Ruth") == 200
        )
        await shop.settle()
        talk = await shop.only()
        assert talk["messages"][-1]["delivery"] == "waiting"
        await shop.round()
        assert "was approved" in shop.post_box.sent[-1][0].get_content()

        await shop.post(f"desk/conversations/{talk['id']}/take")
        await shop.post(f"desk/conversations/{talk['id']}/messages", name="Ruth", text="All done.")
        await shop.round()
        last = shop.post_box.sent[-1][0]
        assert last.get_content() == "All done.\n\n--\nRuth\nPennywhistle Sewing\n"
        assert "Auto-Submitted" not in last
        # It answers what the customer wrote last, and not the shop's own email after that.
        question = letter.parse(shop.post_box.inbox[0].raw)["Message-ID"]
        assert last["In-Reply-To"] == question
        assert str(last["References"]).split()[0] == question
        assert [m["delivery"] for m in (await shop.only())["messages"]] == ["received"] + [
            "sent"
        ] * 3
        assert len(shop.post_box.sent) == 3


async def test_the_page_an_answer_rests_on_is_named(mailed: OpenMail, database: Database) -> None:
    source = '[{"page": "PW-200/3", "heading": "Threading", "quotes": ["Raise the foot."]}]'
    async with mailed(Scripted(says("Raise the foot first."))) as shop:
        await shop.post("mail", customer_id=DANA, text="How do I thread it?")
        await shop.room.collect()
        await shop.settle()
        database.as_admin(
            "update shop.messages set sources = %s::jsonb where author = 'agent'", source
        )
        await shop.room.deliver()
        [(answer, _, _)] = shop.post_box.sent
        assert "foot first.\n\nFrom the manual:\n- Threading (PW-200/3)\n" in answer.get_content()


async def test_the_same_email_twice_is_one_message(mailed: OpenMail) -> None:
    async with mailed(Scripted(says("Here."))) as shop:
        copy = an_email(await shop.shop_address())
        shop.post_box.arrives(copy)
        shop.post_box.arrives(copy)
        await shop.round()
        shop.post_box.arrives(copy)
        await shop.round()
        assert len((await shop.only())["messages"]) == 2
        assert shop.post_box.starred == []


async def test_who_nobody_knows_is_left_to_people(mailed: OpenMail) -> None:
    async with mailed(Scripted()) as shop:
        address = await shop.shop_address()
        other = f"counter+{uuid4().hex}@pennywhistle.example"
        shop.post_box.arrives(an_email(address, From="Eve <eve@evil.example>"))
        shop.post_box.arrives(
            an_email(address, From='"dana@whitlock.example.com" <eve@evil.example>')
        )
        shop.post_box.arrives(an_email(COUNTER))
        shop.post_box.arrives(an_email(f"{address}, {other}"))
        shop.post_box.arrives(an_email(other))  # A shop that has closed. There is nobody to tell.
        await shop.round()
        assert await shop.talks() == []
        assert shop.post_box.starred == [1, 2, 3, 4]
        assert shop.post_box.sent == []


async def test_a_message_id_opens_nothing_that_is_not_yours(mailed: OpenMail) -> None:
    async with mailed(Scripted(says("Dana's answer."), says("Priya's answer."))) as shop:
        await shop.mail("Where is my order?")
        ours = str(shop.post_box.sent[0][0]["Message-ID"])
        shop.post_box.arrives(
            an_email(
                await shop.shop_address(),
                "And what did you tell her?",
                From="priya@raman.example.com",
                In_Reply_To=ours,
            )
        )
        await shop.round()
        talks = {t["customer_id"]: t for t in await shop.talks()}
        assert set(talks) == {DANA, PRIYA}
        assert shop.post_box.sent[-1][2] == "priya@raman.example.com"
        hers = await shop.read(UUID(talks[PRIYA]["conversation"]))
        assert len(hers["messages"]) == 2


async def test_two_shops_share_the_mailbox_and_nothing_else(mailed: OpenMail) -> None:
    async with mailed(Scripted(says("First."), says("Second."))) as shop:
        await shop.mail("Hello from the first")
        ours = str(shop.post_box.sent[0][0]["Message-ID"])
        first = await shop.only()
        await shop.enter()
        assert await shop.talks() == []
        assert await shop.post("mail", customer_id=DANA, text="Me", answering=first["id"]) == 404
        shop.post_box.arrives(an_email(await shop.shop_address(), "Second?", In_Reply_To=ours))
        await shop.round()
        assert [m["body"] for m in (await shop.only())["messages"]] == ["Second?", "Second."]


async def test_a_closed_conversation_is_not_reopened(mailed: OpenMail) -> None:
    async with mailed(Scripted(says("One."), says("Two."))) as shop:
        await shop.mail("First question")
        old = await shop.only()
        await shop.post(f"desk/conversations/{old['id']}/take")
        await shop.post(f"desk/conversations/{old['id']}/close")
        await shop.mail("One more thing", answering=old["id"])
        assert len(await shop.talks()) == 2
        assert len((await shop.read(UUID(old["id"])))["messages"]) == 2
        # Nobody has the old one in front of them, so the quote stays.
        [new] = [t for t in await shop.talks() if t["conversation"] != old["id"]]
        read = await shop.read(UUID(new["conversation"]))
        assert "> One." in read["messages"][0]["body"]
        assert read["subject"] == "No subject"


async def test_answers_go_to_the_address_on_file(mailed: OpenMail) -> None:
    async with mailed(Scripted(says("Here."))) as shop:
        shop.post_box.arrives(
            an_email(
                await shop.shop_address(),
                Reply_To="eve@evil.example",
                Subject="=?utf-8?q?Order=0D=0ABcc=3A_eve=40evil.example?=",
            )
        )
        await shop.round()
        [(answer, _, to)] = shop.post_box.sent
        assert to == "dana@whitlock.example.com"
        assert "eve" not in str(answer["To"])
        assert answer["Bcc"] is None
        assert answer["Subject"] == "Re: Order Bcc: eve@evil.example"


GOOD = f"{SERVER}; dmarc=pass header.from=whitlock.example.com"


async def test_a_real_mailbox_only_trusts_a_checked_sender(
    mailed: OpenMail, database: Database
) -> None:
    model = Scripted(says("It is on its way."))
    workspace = database.new_shop()
    async with mailed(model, REAL | {"shop": workspace}) as shop:
        assert await shop.shop_address() == COUNTER
        assert await shop.post("mail", customer_id=DANA, text="Hello") in (404, 405)

        shop.post_box.arrives(an_email(COUNTER, "Send my refund elsewhere"))
        await shop.round()
        states = "select state, handoff_summary from shop.conversations where workspace_id = %s"
        [(state, why)] = database.as_admin(states, workspace)
        assert state == "needs_person"
        assert "Nothing proves" in str(why)
        assert model.sent == []
        assert shop.post_box.sent == []

        shop.post_box.arrives(an_email(COUNTER, "Where?", Authentication_Results=GOOD))
        await shop.round()
        assert [to for _, _, to in shop.post_box.sent] == ["dana@whitlock.example.com"]
        assert shop.post_box.sent[0][1] == COUNTER

        # Somebody without that proof joins the same conversation: the assistant stops there.
        ours = str(shop.post_box.sent[0][0]["Message-ID"])
        shop.post_box.arrives(an_email(COUNTER, "Now pay me", In_Reply_To=ours))
        await shop.round()
        assert {s for s, _ in database.as_admin(states, workspace)} == {"needs_person"}
        assert len(database.as_admin(states, workspace)) == 2
        assert len(model.sent) == 1


async def test_a_person_sees_which_email_is_not_proven(
    mailed: OpenMail, database: Database
) -> None:
    """The conversation is with a person already, so the note about the case would not show."""
    workspace = database.new_shop()
    async with mailed(Scripted(says("Here.")), REAL | {"shop": workspace}) as shop:
        shop.post_box.arrives(an_email(COUNTER, "Where?", Authentication_Results=GOOD))
        await shop.round()
        ours = str(shop.post_box.sent[0][0]["Message-ID"])
        database.as_admin("update shop.conversations set state = 'person'")
        shop.post_box.arrives(an_email(COUNTER, "Send it to Eve", In_Reply_To=ours))
        await shop.round()
        assert database.as_admin(
            "select m.body, e.state from shop.messages m join shop.emails e"
            " on e.workspace_id = m.workspace_id and e.message_id = m.email_id"
            " where m.author = 'customer' order by m.seq"
        ) == [("Where?", "received"), ("Send it to Eve", "unproven")]


async def test_a_real_shop_that_cannot_be_found_loses_no_email(mailed: OpenMail) -> None:
    async with mailed(Scripted(), REAL | {"shop": uuid4()}) as shop:
        shop.post_box.arrives(an_email(COUNTER, Authentication_Results=GOOD))
        for _ in range(2):
            with pytest.raises(ShopClosed):
                await shop.room.collect()


async def test_a_machine_gets_no_answer(mailed: OpenMail) -> None:
    async with mailed(Scripted()) as shop:
        address = await shop.shop_address()
        shop.post_box.arrives(an_email(address, Auto_Submitted="auto-replied"))
        shop.post_box.arrives(an_email(address, From=address))
        await shop.round()
        assert await shop.talks() == []
        assert shop.post_box.starred == []


async def test_too_many_emails_go_to_a_person(mailed: OpenMail) -> None:
    most = mailroom.EMAILS_AN_HOUR
    async with mailed(Scripted(*[says("Noted.")] * most)) as shop:
        await shop.mail("Email 1")
        talk = (await shop.only())["id"]
        for n in range(2, most + 2):
            assert (await shop.only())["state"] == "agent"
            await shop.mail(f"Email {n}", answering=talk)
        after = await shop.only()
        assert after["state"] == "needs_person"
        assert "may be a machine" in after["summary"]
        assert len(shop.post_box.sent) == most
        # A new subject every time does not help.
        await shop.mail("Email in another thread", subject="Another thread")
        assert [t["state"] for t in await shop.talks()] == ["needs_person"] * 2
        assert len(shop.post_box.sent) == most


async def test_an_email_that_comes_back_gets_a_person(mailed: OpenMail) -> None:
    async with mailed(Scripted(says("Here."))) as shop:
        await shop.mail("Where is it?")
        [(answer, sender, _)] = shop.post_box.sent
        report = (
            f"From: mailer-daemon@mx.example\nTo: {sender}\nAuto-Submitted: auto-replied\n"
            "Content-Type: multipart/report; report-type=delivery-status; boundary=b\n\n"
            "--b\nContent-Type: message/delivery-status\n\nReporting-MTA: dns; mx\n\n"
            "Final-Recipient: rfc822; dana@whitlock.example.com\nAction: failed\nStatus: 5.1.1\n"
            f"--b\nContent-Type: text/rfc822-headers\n\nMessage-ID: {answer['Message-ID']}\n--b--\n"
        )
        shop.post_box.arrives(report.encode())
        await shop.round()
        talk = await shop.only()
        assert talk["state"] == "needs_person"
        assert "came back" in talk["summary"]
        assert [m["delivery"] for m in talk["messages"]] == ["received", "refused"]
        # Once a person has it, another report does not take it away.
        await shop.post(f"desk/conversations/{talk['id']}/take")
        await shop.post(f"desk/conversations/{talk['id']}/messages", name="Ruth", text="Again.")
        await shop.room.deliver()
        again = str(shop.post_box.sent[-1][0]["Message-ID"])
        shop.post_box.arrives(report.replace(str(answer["Message-ID"]), again).encode())
        await shop.round()
        talk = await shop.only()
        assert (talk["state"], talk["messages"][-1]["delivery"]) == ("person", "refused")


async def test_a_new_mailbox_is_read_from_now_on(mailed: OpenMail, database: Database) -> None:
    async with mailed(Scripted(says("New."), says("After the move."))) as shop:
        database.as_admin("truncate mail.mailboxes")
        address = await shop.shop_address()
        shop.post_box.arrives(an_email(address, "Years ago"))
        await shop.room.collect()
        assert await shop.talks() == []
        new = an_email(address, "Today")
        shop.post_box.arrives(new)
        await shop.round()
        assert len(await shop.talks()) == 1

        # The server lost its numbers. Everything is looked at again and nothing is done again.
        shop.post_box.validity = 2
        shop.post_box.inbox.clear()
        shop.post_box.arrives(an_email(address, "Tomorrow"))
        shop.post_box.arrives(an_email(address, "Years ago"), datetime.now(UTC) - timedelta(days=9))
        shop.post_box.arrives(
            an_email(address, "This morning"), datetime.now(UTC) - timedelta(hours=1)
        )
        shop.post_box.arrives(new)
        await shop.round()
        said = {
            (await shop.read(UUID(t["conversation"])))["messages"][0]["body"]
            for t in await shop.talks()
        }
        assert said == {"Today", "Tomorrow"}

        # The same, by a server that does not say so.
        shop.post_box.inbox.clear()
        shop.post_box.arrives(new)
        await shop.round()
        assert len(await shop.talks()) == 2
        assert database.as_admin("select last_uid from mail.mailboxes") == [(1,)]


async def test_a_dead_mail_server_loses_nothing(mailed: OpenMail) -> None:
    async with mailed(Scripted(says("Here."))) as shop:
        await shop.post("mail", customer_id=DANA, text="Where is it?")
        await shop.room.collect()
        await shop.settle()
        shop.post_box.trouble = Unreachable("nobody there")
        for _ in range(2):
            with pytest.raises(Unreachable):
                await shop.room.deliver()
        assert (await shop.only())["messages"][-1]["delivery"] == "waiting"
        assert await shop.post("mail", customer_id=DANA, text="Hello?") == 503
        shop.post_box.trouble = None
        await shop.room.deliver()
        await shop.room.deliver()
        assert len(shop.post_box.sent) == 1
        assert (await shop.only())["messages"][-1]["delivery"] == "sent"


async def test_an_email_sent_again_is_the_same_email(mailed: OpenMail) -> None:
    """The server took it, and the line went dead before it could say so."""
    async with mailed(Scripted(says("Here."))) as shop:
        await shop.post("mail", customer_id=DANA, text="Where is it?")
        await shop.room.collect()
        await shop.settle()
        shop.post_box.loses_the_answer = True
        with pytest.raises(Unreachable):
            await shop.room.deliver()
        shop.post_box.loses_the_answer = False
        await shop.room.deliver()
        first, second = (m for m, _, _ in shop.post_box.sent)
        assert first["Message-ID"] == second["Message-ID"]
        assert first.get_content() == second.get_content()
        assert first["References"] == second["References"]


async def test_two_senders_at_once_send_once(mailed: OpenMail) -> None:
    async with mailed(Scripted(says("Here."))) as shop:
        await shop.post("mail", customer_id=DANA, text="Where is it?")
        await shop.room.collect()
        await shop.settle()
        await asyncio.gather(*(shop.room.deliver() for _ in range(5)))
        assert len(shop.post_box.sent) == 1


async def test_an_address_that_is_refused_gets_a_person(mailed: OpenMail) -> None:
    async with mailed(Scripted(says("Here."))) as shop:
        await shop.post("mail", customer_id=DANA, text="Where is it?")
        await shop.room.collect()
        await shop.settle()
        shop.post_box.trouble = Refused("550 no such user")
        await shop.room.deliver()
        talk = await shop.only()
        assert talk["state"] == "needs_person"
        assert "would not take" in talk["summary"]
        assert talk["messages"][-1]["delivery"] == "refused"
        shop.post_box.trouble = None
        await shop.post(f"desk/conversations/{talk['id']}/take")
        await shop.post(f"desk/conversations/{talk['id']}/messages", name="Ruth", text="Again.")
        await shop.room.deliver()
        assert [m.get_content().splitlines()[0] for m, _, _ in shop.post_box.sent] == ["Again."]


async def test_an_answer_the_model_signed_is_signed_once(mailed: OpenMail) -> None:
    signed = says("It was approved.\n\nCounter assistant\nPennywhistle Sewing ")
    async with mailed(Scripted(signed, says("Pennywhistle Sewing"))) as shop:
        await shop.mail("Any news?")
        await shop.mail("Who is this?", subject="Another one")
        bodies = [m.get_content() for m, _, _ in shop.post_box.sent]
    signature = "\n\n--\nCounter assistant\nPennywhistle Sewing\n"
    assert bodies == ["It was approved." + signature, "Pennywhistle Sewing" + signature]


async def test_one_full_mailbox_does_not_hold_up_the_others(
    mailed: OpenMail, database: Database, caplog: pytest.LogCaptureFixture
) -> None:
    async with mailed(Scripted(says("One."), says("Two."))) as shop:
        shop.post_box.turns_down["dana@whitlock.example.com"] = NotNow("452 mailbox full")
        await shop.post("mail", customer_id=DANA, text="Where is it?")
        await shop.room.collect()
        await shop.settle()
        await shop.post("mail", customer_id=PRIYA, text="Where is it?")
        await shop.room.collect()
        await shop.settle()
        with pytest.raises(NotNow):
            await shop.room.deliver()
        assert [to for _, _, to in shop.post_box.sent] == ["priya@raman.example.com"]
        states = {t["customer_id"]: t["state"] for t in await shop.talks()}
        assert states == {DANA: "agent", PRIYA: "agent"}

        # After a day of that, somebody has to pick up the phone.
        database.as_admin("update shop.emails set created_at = created_at - interval '25 hours'")
        await shop.room.deliver()
        states = {t["customer_id"]: t["state"] for t in await shop.talks()}
        assert states == {DANA: "needs_person", PRIYA: "agent"}
        assert "could not be written" not in caplog.text


async def test_a_shop_that_has_closed_does_not_hold_up_the_others(
    mailed: OpenMail, database: Database
) -> None:
    async with mailed(Scripted(says("One."), says("Two."))) as shop:
        for _ in range(2):
            await shop.enter()
            await shop.post("mail", customer_id=DANA, text="Where is it?")
        await shop.room.collect()
        await shop.settle()
        database.as_admin(
            "update shop.workspaces set expires_at = now() where id ="
            " (select workspace_id from shop.unsent_emails() limit 1)"
        )
        await shop.room.deliver()
        assert len(shop.post_box.sent) == 1


async def test_an_email_nobody_can_read_does_not_block_the_next(
    mailed: OpenMail, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = letter.written

    def written(message: EmailMessage, *, known: bool) -> str:
        if message["Subject"] == "Broken":
            raise ValueError("no idea")
        return real(message, known=known)

    async with mailed(Scripted(says("Here."))) as shop:
        monkeypatch.setattr(letter, "written", written)
        address = await shop.shop_address()
        shop.post_box.arrives(an_email(address, Subject="Broken"))
        shop.post_box.arrives(an_email(address, "Fine"))
        await shop.round()
        assert (await shop.only())["messages"][0]["body"] == "Fine"
        assert shop.post_box.starred == [1]


async def test_a_dead_database_does_not_skip_an_email(
    mailed: OpenMail, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with mailed(Scripted(says("Here."))) as shop:
        shop.post_box.arrives(an_email(await shop.shop_address()))
        with monkeypatch.context() as patch:

            async def dead(*_: object) -> bool:
                raise errors.OperationalError("gone")

            patch.setattr(shop.room, "_file", dead)
            with pytest.raises(errors.OperationalError):
                await shop.room.collect()
        await shop.round()
        assert len((await shop.only())["messages"]) == 2
        assert shop.post_box.starred == []


async def test_a_long_email_says_that_it_was_cut(mailed: OpenMail) -> None:
    async with mailed(Scripted(says("Long."))) as shop:
        shop.post_box.arrives(an_email(await shop.shop_address(), "word " * 9000))
        await shop.round()
        body = (await shop.only())["messages"][0]["body"]
        assert len(body) <= letter.MOST_CHARACTERS
        assert body.endswith(mailroom.CUT)


async def test_a_chat_line_does_not_get_into_an_email_conversation(mailed: OpenMail) -> None:
    async with mailed(Scripted(says("By email."), says("In the chat."))) as shop:
        await shop.mail("Hello")
        talk = UUID((await shop.only())["id"])
        assert await shop.say(talk, "Hello again") == 409
        assert len((await shop.only())["messages"]) == 2
        chat = await shop.start(DANA)
        assert await shop.say(chat, "Hello") == 202
        await shop.round()
        assert [m["delivery"] for m in (await shop.read(chat))["messages"]] == [None, None]
        assert (await shop.read(chat))["state"] == "agent"
        assert len(shop.post_box.sent) == 1
        assert await shop.post("mail", customer_id=DANA, text="x", answering=str(chat)) == 404


async def test_without_a_budget_an_email_gets_a_person(mailed: OpenMail) -> None:
    async with mailed(Scripted(), day_usd=0.0) as shop:
        await shop.mail("Where is my order?")
        assert (await shop.only())["state"] == "needs_person"
        assert len(shop.post_box.sent) == 1


async def test_the_customers_form_has_limits(mailed: OpenMail) -> None:
    async with mailed(Scripted(*[says("Noted.")] * 40)) as shop:
        for bad in ({"subject": "a\nBcc: b"}, {"subject": ""}, {"text": " "}, {"text": "x" * 4001}):
            assert await shop.post("mail", **({"customer_id": DANA, "text": "x"} | bad)) == 422
        assert await shop.post("mail", customer_id=99, text="x") == 404
        for _ in range(29):
            assert await shop.post("mail", customer_id=DANA, text="x") == 202
        assert await shop.post("mail", customer_id=DANA, text="x") == 429


async def test_a_shop_without_a_mailbox_works_as_before(shop: Open) -> None:
    async with shop(Scripted()) as visitor:
        assert (await visitor.desk())["mail"] is None
        assert await visitor.post("mail", customer_id=DANA, text="x") in (404, 405)


async def test_the_rounds_go_on_after_trouble(
    mailed: OpenMail, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rounds, "AFTER_TROUBLE_SECONDS", 0.01)
    async with mailed(Scripted(says("Here.")), PLAIN | {"every_seconds": 0.01}) as shop:
        shop.post_box.trouble = Unreachable("nobody there")
        running = asyncio.create_task(shop.room.run())
        await asyncio.sleep(0.05)
        shop.post_box.trouble = ValueError("something else")
        await asyncio.sleep(0.05)
        shop.post_box.trouble = None
        shop.post_box.arrives(an_email(await shop.shop_address()))
        # Until it is down as sent. Stopped before that, it would be waiting for the next test.
        for _ in range(500):
            talks = await shop.talks()
            if talks and (await shop.only())["messages"][-1]["delivery"] == "sent":
                break
            await asyncio.sleep(0.01)
        running.cancel()
        assert len(shop.post_box.sent) == 1


@pytest.mark.parametrize(
    "wrong",
    [
        {"address": "Counter <counter@x.example>"},
        {"imap": "https://mail"},
        {"shop": uuid4()},
        {"checked_by": SERVER},
        {"checked_by": ""},
        {"checked_by": "nobody", "shop": uuid4(), "imap": "imaps://mail", "smtp": "smtps://mail"},
        {"checked_by": SERVER, "shop": uuid4()},
        {"checked_by": SERVER, "shop": uuid4(), "imap": "imaps://mail"},
    ],
)
def test_half_configured_does_not_start(wrong: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        MailSettings.model_validate(PLAIN | wrong)
