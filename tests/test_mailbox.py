"""The connector against a real IMAP and SMTP server: GreenMail, set up as compose.yaml does it.

docker run --rm -d --name counter-clerk-test-mail --read-only --tmpfs /tmp --cap-drop ALL \\
  -p 127.0.0.1:55425:3025 -p 127.0.0.1:55443:3143 -e GREENMAIL_OPTS="\\
  -Dgreenmail.smtp.hostname=0.0.0.0 -Dgreenmail.smtp.port=3025 \\
  -Dgreenmail.imap.hostname=0.0.0.0 -Dgreenmail.imap.port=3143 -Dgreenmail.users.login=email \\
  -Dgreenmail.users=counter:local-only@pennywhistle.example" \\
  greenmail/standalone:2.1.17@sha256:5ea864820ea8f3ab478c816690ca5c7aded46f57d063100daf28a74ec785f103

COUNTER_TEST_MAIL=127.0.0.1:55443:55425 pytest tests/test_mailbox.py
"""

import asyncio
import imaplib
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from uuid import uuid4

import pytest
from conftest import DANA, Database, Open
from fakes import REFUND, Scripted, calls, says

from counterclerk import letter, mailbox
from counterclerk.mailbox import Mailbox
from counterclerk.rounds import Refused, Unreachable

TODAY = datetime.now(UTC).date()


@pytest.fixture
def server() -> tuple[str, str]:
    where = os.environ.get("COUNTER_TEST_MAIL")
    if not where:
        reason = "COUNTER_TEST_MAIL is not set"
        if os.environ.get("CI"):
            pytest.fail(reason)
        pytest.skip(reason)
    host, imap, smtp = where.split(":")
    return f"imap://{host}:{imap}", f"smtp://{host}:{smtp}"


@pytest.fixture
def address() -> str:
    """A mailbox nobody has used, because the server makes one for every new address."""
    return f"counter-{uuid4().hex[:8]}@pennywhistle.example"


@pytest.fixture
def box(server: tuple[str, str], address: str) -> Iterator[Mailbox]:
    box = Mailbox(address, address, *server)
    box.send(
        an_email(address, "The first one makes the mailbox"), "dana@whitlock.example.com", address
    )
    yield box


def an_email(to: str, text: str, subject: str = "Olá, a question") -> EmailMessage:
    message = EmailMessage()
    message["From"] = "Dana Whitlock <dana@whitlock.example.com>"
    message["To"] = to
    message["Subject"] = subject
    message["Message-ID"] = f"<{uuid4().hex}@whitlock.example.com>"
    message.set_content(text)
    return message


def test_what_was_sent_is_read_once_and_in_order(box: Mailbox, address: str) -> None:
    validity, upcoming = box.state()
    assert validity > 0
    assert box.after(upcoming - 1, TODAY) == []
    for n in range(3):
        box.send(an_email(address, f"Número {n}"), "dana@whitlock.example.com", address)
    found = box.after(upcoming - 1, TODAY - timedelta(days=1))
    assert [a.uid for a in found] == [upcoming, upcoming + 1, upcoming + 2]
    read = [letter.parse(a.raw) for a in found]
    assert [letter.written(m, known=False) for m in read] == ["Número 0", "Número 1", "Número 2"]
    assert letter.subject(read[0]) == "Olá, a question"
    assert all(abs(datetime.now(UTC) - a.at) < timedelta(minutes=1) for a in found)
    # Asking for what comes after the last one gives nothing, whatever "8:*" matches.
    assert box.after(found[-1].uid, TODAY - timedelta(days=1)) == []
    assert box.after(upcoming - 1, TODAY + timedelta(days=2)) == []
    assert box.state() == (validity, upcoming + 3)


def test_reading_leaves_the_mailbox_as_it_was(
    box: Mailbox, address: str, server: tuple[str, str]
) -> None:
    box.state()
    box.send(an_email(address, "Hello"), "dana@whitlock.example.com", address)
    _, upcoming = box.state()
    [found] = box.after(upcoming - 2, TODAY - timedelta(days=1))

    def flags() -> bytes:
        host, port = server[0].removeprefix("imap://").split(":")
        with imaplib.IMAP4(host, int(port), timeout=10) as other:
            other.login(address, address)
            other.select("INBOX", readonly=True)
            return bytes(other.uid("FETCH", str(found.uid), "(FLAGS)")[1][0])

    assert b"Seen" not in flags() and b"Flagged" not in flags()
    box.star(found.uid)
    assert b"Flagged" in flags() and b"Seen" not in flags()


def test_only_the_start_of_a_huge_email_is_fetched(
    box: Mailbox, address: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mailbox, "MOST_BYTES", 5000)
    _, upcoming = box.state()
    message = an_email(address, "Read this")
    message.add_attachment(b"x" * 300_000, maintype="image", subtype="png", filename="a.png")
    box.send(message, "dana@whitlock.example.com", address)
    [found] = box.after(upcoming - 1, TODAY - timedelta(days=1))
    assert len(found.raw) == 5000
    assert letter.written(letter.parse(found.raw), known=False).startswith("Read this")


def test_a_lost_connection_is_opened_again(box: Mailbox) -> None:
    before = box.state()
    assert box._open is not None
    box._open.shutdown()
    with pytest.raises(Unreachable):
        box.state()
    assert box.state() == before


def test_nobody_there(address: str) -> None:
    box = Mailbox(address, address, "imap://127.0.0.1:1", "smtp://127.0.0.1:1")
    with pytest.raises(Unreachable):
        box.state()
    with pytest.raises(Unreachable):
        box.send(an_email(address, "x"), "dana@whitlock.example.com", address)


@pytest.mark.anyio
async def test_a_refund_from_the_first_email_to_the_last(
    database: Database, shop: Open, server: tuple[str, str], address: str
) -> None:
    """The whole way: Dana's email goes in over SMTP, and the answers are in Dana's mailbox."""
    # The mailroom serves every shop there is, so what other tests left must not be waiting.
    database.as_admin("delete from shop.conversations")
    database.as_admin("truncate mail.mailboxes")
    imap, smtp = server
    dana = Mailbox("dana@whitlock.example.com", "dana@whitlock.example.com", imap, smtp)
    hello = an_email("dana@whitlock.example.com", "The first one makes the mailbox")
    await asyncio.to_thread(dana.send, hello, address, "dana@whitlock.example.com")
    await asyncio.to_thread(dana.send, hello, address, address)
    _, upcoming = await asyncio.to_thread(dana.state)
    mail = {"address": address, "password": address, "imap": imap, "smtp": smtp}
    mail["checked_by"] = "nobody"
    async with shop(Scripted(calls(REFUND), says("I have asked for it.")), mail=mail) as visitor:
        room = visitor.app.state.mailroom
        await room.collect()
        text = "The walking foot from order 1042 does not fit. Refund?"
        assert await visitor.post("mail", customer_id=DANA, text=text, subject="Refund") == 202
        await room.collect()
        await visitor.settle()
        await room.deliver()
        [request] = (await visitor.desk())["requests"]
        await visitor.post(f"desk/requests/{request['ref']}", decision="approve", by="Rosa")
        await visitor.settle()
        await room.deliver()
        [talk] = (await visitor.desk())["conversations"]
        assert (talk["channel"], talk["subject"]) == ("email", "Refund")
    found = await asyncio.to_thread(dana.after, upcoming - 1, TODAY - timedelta(days=1))
    first, second = (letter.parse(a.raw) for a in found)
    assert "I have asked for it." in first.get_content()
    assert "was approved" in second.get_content()
    assert second["In-Reply-To"] == first["In-Reply-To"]
    assert str(second["References"]).split() == [first["In-Reply-To"], first["Message-ID"]]
    assert first["Subject"] == "Re: Refund"


def test_refused_and_unreachable_are_not_the_same() -> None:
    assert not issubclass(Refused, Unreachable)
