"""One mailbox, over IMAP and SMTP. What an email means is decided in mailroom.py.

Everything here blocks, and belongs in a thread. One thread at a time: the connection is shared.
"""

import imaplib
import re
import smtplib
import ssl
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, date, datetime
from email.message import EmailMessage
from typing import NamedTuple, Protocol
from urllib.parse import urlsplit

TIMEOUT = 20
# Of each email. The words come first and the attachments, which nobody here opens, behind them.
MOST_BYTES = 250_000
AT_ONCE = 20
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
PORTS = {"imap": 143, "imaps": 993, "smtp": 25, "smtps": 465, "smtp+starttls": 587}


class Unreachable(Exception):
    """The mail server did not answer, or not with sense. Worth trying again later."""


class NotNow(Exception):
    """The mail server is there, and does not take this one email at the moment."""


class Refused(Exception):
    """The mail server will not take this email, now or later."""


class Arrived(NamedTuple):
    uid: int
    at: datetime
    raw: bytes


class Post(Protocol):
    def state(self) -> tuple[int, int]:
        """What the numbers of the emails belong to, and the number the next one will get."""

    def after(self, uid: int, since: date) -> list[Arrived]:
        """The next few emails, oldest first. Reading them does not mark them as read."""

    def star(self, uid: int) -> None:
        """Leave a mark for the people who read this mailbox."""

    def send(self, message: EmailMessage, sender: str, to: str) -> None: ...


class Mailbox:
    def __init__(self, address: str, password: str, imap: str, smtp: str) -> None:
        self._address = address
        self._password = password
        self._imap, self._smtp = urlsplit(imap), urlsplit(smtp)
        self._open: imaplib.IMAP4 | None = None

    def state(self) -> tuple[int, int]:
        with self._inbox() as inbox:
            _ok(inbox.select("INBOX"))
            validity, upcoming = (
                int(inbox.response(name)[1][0]) for name in ("UIDVALIDITY", "UIDNEXT")
            )
            return validity, upcoming

    def after(self, uid: int, since: date) -> list[Arrived]:
        with self._inbox() as inbox:
            day = f"{since.day:02}-{MONTHS[since.month - 1]}-{since.year}"
            [found] = _ok(inbox.uid("SEARCH", "UID", f"{uid + 1}:*", "SINCE", day))
            # "7:*" always matches the last email there is, even when that is number 3.
            uids = sorted(u for u in map(int, (found or b"").split()) if u > uid)
            return [a for u in uids[:AT_ONCE] if (a := self._fetch(inbox, u))]

    def star(self, uid: int) -> None:
        with self._inbox() as inbox:
            _ok(inbox.uid("STORE", str(uid), "+FLAGS", r"(\Flagged)"))

    def send(self, message: EmailMessage, sender: str, to: str) -> None:
        try:
            server = self._connect()
            try:
                server.send_message(message, sender, [to])
            finally:
                # It has the email or it does not. A clumsy goodbye must not send it again.
                with suppress(OSError, smtplib.SMTPException):
                    server.quit()
        except smtplib.SMTPRecipientsRefused as error:
            code, reason = error.recipients[to]
            raise (Refused if code >= 500 else NotNow)(f"{code} {reason!r}") from error
        except (smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as error:
            refused = error.smtp_code >= 500
            raise (Refused if refused else NotNow)(str(error)) from error
        except (OSError, smtplib.SMTPException) as error:
            raise Unreachable(f"SMTP: {error!r}") from error

    def _fetch(self, inbox: imaplib.IMAP4, uid: int) -> Arrived | None:
        what = f"(INTERNALDATE BODY.PEEK[]<0.{MOST_BYTES}>)"
        parts = _ok(inbox.uid("FETCH", str(uid), what))
        raw = [p[1] for p in parts if isinstance(p, tuple)]
        if not raw:
            return None  # Somebody deleted it in the meantime.
        about = b" ".join(p[0] if isinstance(p, tuple) else p or b"" for p in parts)
        at = imaplib.Internaldate2tuple(about)
        if at is None:
            raise imaplib.IMAP4.error(f"no date on email {uid}")
        return Arrived(uid, datetime.fromtimestamp(time.mktime(at), UTC), raw[0])

    @contextmanager
    def _inbox(self) -> Iterator[imaplib.IMAP4]:
        try:
            if self._open is None:
                host, port = self._imap.hostname or "", self._imap.port or PORTS[self._imap.scheme]
                if self._imap.scheme == "imaps":
                    secure = ssl.create_default_context()
                    self._open = imaplib.IMAP4_SSL(host, port, ssl_context=secure, timeout=TIMEOUT)
                else:
                    self._open = imaplib.IMAP4(host, port, timeout=TIMEOUT)
                self._open.login(self._address, self._password)
            yield self._open
        except (OSError, imaplib.IMAP4.error, TypeError, ValueError) as error:
            # Start over with a new connection. What is half read in this one means nothing.
            if self._open is not None:
                with suppress(OSError, imaplib.IMAP4.error):
                    self._open.shutdown()
                self._open = None
            raise Unreachable(f"IMAP: {error!r}") from error

    def _connect(self) -> smtplib.SMTP:
        host, port = self._smtp.hostname or "", self._smtp.port or PORTS[self._smtp.scheme]
        secure = ssl.create_default_context()
        if self._smtp.scheme == "smtps":
            server: smtplib.SMTP = smtplib.SMTP_SSL(host, port, context=secure, timeout=TIMEOUT)
        else:
            server = smtplib.SMTP(host, port, timeout=TIMEOUT)
        try:
            if self._smtp.scheme == "smtp+starttls":
                server.starttls(context=secure)
            if self._smtp.scheme != "smtp":  # A password only goes where nobody can listen.
                server.login(self._address, self._password)
        except BaseException:
            server.close()
            raise
        return server


def _ok[T](answer: tuple[str, list[T]]) -> list[T]:
    status, data = answer
    if status != "OK":
        raise imaplib.IMAP4.error(f"{status}: {data!r}")
    return data


def is_address(text: str) -> bool:
    return re.fullmatch(r"[a-z0-9._-]+@[a-z0-9.-]+", text) is not None
