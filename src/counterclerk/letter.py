"""What an email says and who it is from. Nothing here reads a mailbox or the database.

People and the model read the same text, so neither can be shown something the other is not.
"""

import hashlib
import re
from collections.abc import Iterator
from email import message_from_bytes, policy
from email.message import EmailMessage
from html.parser import HTMLParser
from typing import NamedTuple, cast

MOST_CHARACTERS = 20_000
MOST_SUBJECT = 200
# No line a mail program writes around a quote is longer. Longer ones are not searched, because an
# email made for it could keep such a search busy for hours.
MOST_LINE = 300
MOST_HEADER = 10_000
MOST_DEPTH = 5

ID = re.compile(r"<[!-;=?-~]+>")
UNPRINTABLE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
FORWARDED = re.compile(r"\s*(fwd?|enc|wg|tr|rv)\s*:", re.IGNORECASE)
REPLY = re.compile(r"\s*(re|res|aw|sv|antw)\s*:\s*", re.IGNORECASE)
# "On Tue, Jan 12, 2027 at 3:41 PM Pennywhistle Sewing <counter@...> wrote:", in any language. Mail
# programs break it for width, so the date and the address may be on different lines.
DATED = re.compile(r"(\b20\d\d\b|\d{1,2}[:.h]\d{2}).*:$", re.DOTALL)
ADDRESSED = re.compile(r"@.*:$")
# What Outlook puts above the email it quotes, without marking the lines below it.
OUTLOOK = re.compile(
    r"^[ \t]*\*?(?:From|De|Von|Da)\s*:.*\n"
    r"(?:.*\n){0,3}?[ \t]*\*?"
    r"(?:Sent|Date|Enviad[oa](?: em| el)?|Gesendet|Envoyé|Fecha|Data)\s*:.*\n"
    r"(?:.*\n){0,4}?[ \t]*\*?(?:Subject|Assunto|Asunto|Objet|Betreff|Oggetto)\s*:",
    re.MULTILINE | re.IGNORECASE,
)
DIVIDER = re.compile(r"-{2,}[^-]*-{2,}|_{10,}")
SIGNATURE_LINES = 8


class Letter(NamedTuple):
    name: str
    """Its Message-ID."""
    sender: str | None
    recipients: list[str]
    verified: bool
    automatic: bool
    came_back: list[str]
    answers: list[str]
    subject: str
    whole: str
    new: str
    """Without the email it quotes, for whoever has that one already."""


def read(raw: bytes, server: str | None) -> Letter:
    """All there is to know about an email. It takes a while for some, so call it in a thread."""
    message = parse(raw)
    return Letter(
        name=message_id(message, raw),
        sender=sender(message),
        recipients=recipients(message),
        verified=server is not None and verified(message, server),
        automatic=automatic(message),
        came_back=came_back(message),
        answers=answers(message),
        subject=subject(message),
        whole=written(message, known=False),
        new=written(message, known=True),
    )


def parse(raw: bytes) -> EmailMessage:
    message = message_from_bytes(raw, policy=policy.default)
    for part in message.walk():
        # Python takes seconds over a header with thousands of addresses in it. Nobody needs one.
        for name in {n for n, value in part.raw_items() if len(value) > MOST_HEADER}:
            del part[name]
    return message


def message_id(message: EmailMessage, raw: bytes) -> str:
    """The email's own name or, if it came without a usable one, a name made from its content."""
    found = ID.search(str(message.get("Message-ID", "")))
    if found and len(found[0]) <= 500:
        return found[0]
    return f"<{hashlib.sha256(raw).hexdigest()}@no-message-id>"


def answers(message: EmailMessage) -> list[str]:
    """The emails this one says it follows."""
    return [
        i
        for h in ("In-Reply-To", "References")
        for v in message.get_all(h, [])
        for i in ID.findall(str(v))
    ]


def subject(message: EmailMessage) -> str:
    """Without the "Re:"s, on one line."""
    text = " ".join(_clean(str(message.get("Subject", ""))[:2000]).split())
    while found := REPLY.match(text):
        text = text[found.end() :]
    return text[:MOST_SUBJECT].strip() or "No subject"


def sender(message: EmailMessage) -> str | None:
    """The one address it is from. Two of them, or none, is nobody to answer."""
    found = [a for header in message.get_all("From", []) for a in header.addresses]
    return found[0].addr_spec.lower() if len(found) == 1 else None


def recipients(message: EmailMessage) -> list[str]:
    return [
        a.addr_spec.lower()
        for name in ("To", "Cc")
        for header in message.get_all(name, [])
        for a in header.addresses
    ]


def verified(message: EmailMessage, server: str) -> bool:
    """Whether the shop's own mail server checked that the sender's domain really sent it.

    Anybody can write this header. A server puts its own above what the email came with, so only the
    first one in its name counts.
    """
    who = sender(message)
    for header in message.get_all("Authentication-Results", []):
        text = re.sub(r"\([^()]*\)", "", " ".join(str(header).split())).lower()
        name, _, results = text.partition(";")
        if name.split()[:1] != [server.lower()]:
            continue
        for result in results.split(";"):
            words = result.split()
            if words[:1] == ["dmarc=pass"]:
                return who is not None and f"header.from={who.rpartition('@')[2]}" in words
        return False
    return False


def automatic(message: EmailMessage) -> bool:
    """Written by a machine. Answering one is how two machines write to each other all night."""
    said = str(message.get("Auto-Submitted", "no")).split(";")[0].strip().lower()
    return (
        said != "no"
        or str(message.get("Precedence", "")).strip().lower()
        in ("bulk", "junk", "list", "auto_reply")
        or "List-Id" in message
        or "X-Autoreply" in message
        or str(message.get("Return-Path", "")).strip() == "<>"
        or (sender(message) or "").partition("@")[0] in ("mailer-daemon", "postmaster")
    )


def came_back(message: EmailMessage) -> list[str]:
    """The emails this one reports as not delivered. A delay is not a failure yet."""
    if message.get_content_type() != "multipart/report":
        return []
    parts = list(message.walk())
    failed = any(
        str(status.get("Action", "")).strip().lower() == "failed"
        for part in parts
        if part.get_content_type() == "message/delivery-status"
        for status in cast(list[EmailMessage], part.get_payload())
    )
    if not failed:
        return []
    found = [str(p.get("Message-ID", "")) for p in parts[1:]]
    found += [_content(p) for p in parts if p.get_content_type() == "text/rfc822-headers"]
    return [i for text in found for i in ID.findall(text)]


def written(message: EmailMessage, *, known: bool) -> str:
    """What the sender wrote. "known" says that the email this one quotes is already here."""
    parts = list(_parts(message))
    text = "\n\n".join(t for t, _ in parts if t.strip())
    text = "\n".join(line.rstrip() for line in _clean(text).splitlines()).strip()
    if known and not FORWARDED.match(str(message.get("Subject", ""))):
        text = _without_quote(text) or text
    text = _without_signature(text) or text
    names = [name for _, name in parts if name]
    if names:
        text += f"\n\n[Attached, not opened: {', '.join(names)}]"
    return text.strip() or "[An empty email]"


def _clean(text: str) -> str:
    """Postgres takes neither a null character nor half of a surrogate pair."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\N{NO-BREAK SPACE}", " ")
    return UNPRINTABLE.sub("", text).encode("utf-8", "replace").decode()


def _parts(part: EmailMessage) -> Iterator[tuple[str, str | None]]:
    """The texts to read in order, and the names of what is attached."""
    kind = part.get_content_type()
    if kind == "multipart/alternative":
        versions = [list(_parts(p)) for p in cast(Iterator[EmailMessage], part.iter_parts())]
        said = [v for v in versions if any(t.strip() for t, _ in v)]
        yield from said[0] if said else []
    elif part.is_multipart() and part.get_content_maintype() == "multipart":
        for inner in cast(Iterator[EmailMessage], part.iter_parts()):
            yield from _parts(inner)
    elif kind in ("text/plain", "text/html") and not part.is_attachment():
        text = _content(part)
        if kind == "text/html":
            text = _Words.of(text)
        elif str(part.get_param("format", "")).lower() == "flowed":
            text = _unflowed(text)
        yield text, None
    elif part.is_attachment() or part.get_content_maintype() != "image":
        name = " ".join(_clean(part.get_filename() or kind).split())
        yield "", name[:80]


def _content(part: EmailMessage) -> str:
    try:
        return str(part.get_content())
    except KeyError, LookupError:  # A character set nobody has heard of.
        raw = part.get_payload(decode=True)
        return raw.decode("latin-1") if isinstance(raw, bytes) else str(part.get_payload())


def _unflowed(text: str) -> str:
    """Lines that a mail program broke for width end in a space."""
    out: list[str] = []
    joining = False
    for line in text.splitlines():
        quoted = line.startswith(">")
        body = line if quoted else line.removeprefix(" ")
        if joining and not quoted:
            out[-1] += body
        else:
            out.append(body)
        joining = body.endswith(" ") and body != "-- " and not quoted
    return "\n".join(out)


def _without_quote(text: str) -> str:
    """Cut the quoted email off the end. Words between quoted lines are an answer to them: keep."""
    if found := OUTLOOK.search(text):
        above, line, last = text[: found.start()].rstrip().rpartition("\n")
        is_divider = len(last) <= MOST_LINE and DIVIDER.fullmatch(last.strip())
        return above.rstrip() if is_divider else above + line + last
    lines = text.splitlines()
    end = len(lines)
    while end and (not lines[end - 1].strip() or lines[end - 1].startswith(">")):
        end -= 1
    if not any(line.startswith(">") for line in lines[end:]):
        return text
    return "\n".join(lines[: _introduction(lines, end)]).rstrip()


def _introduction(lines: list[str], end: int) -> int:
    """Where the line that introduces a quote starts, if there is one right above it."""
    for start in range(end - 1, max(end - 4, -1), -1):
        if not lines[start].strip() or len(lines[start]) > MOST_LINE:
            return end
        if DATED.search("\n".join(lines[start:end])):
            return start
    return end - 1 if end and ADDRESSED.search(lines[end - 1]) else end


def _without_signature(text: str) -> str:
    above, line, below = text.rpartition("\n--\n")
    if not line or below.count("\n") >= SIGNATURE_LINES or "\n>" in f"\n{below}":
        return text
    return above.rstrip()


class _Words(HTMLParser):
    """The words of an HTML email, one line per block, with "> " in front of what it quotes."""

    SKIP = frozenset({"head", "style", "script", "title", "template"})
    BLOCKS = frozenset(
        {
            "p",
            "div",
            "tr",
            "table",
            "ul",
            "ol",
            "li",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "hr",
            "pre",
        }
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._lines: list[tuple[int, str]] = [(0, "")]
        self._skipping = 0
        self._quoting = 0

    @classmethod
    def of(cls, html: str) -> str:
        words = cls()
        words.feed(html)
        words.close()
        lines = [
            "> " * min(depth, MOST_DEPTH) + " ".join(text.split()) for depth, text in words._lines
        ]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines))

    def _new_line(self) -> None:
        self._lines.append((self._quoting, ""))

    def _new_block(self) -> None:
        if self._lines[-1][1].strip():
            self._new_line()
        else:
            self._lines[-1] = (self._quoting, "")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self._skipping += 1
        elif tag == "br":
            self._new_line()
        elif tag == "blockquote":
            self._quoting += 1
            self._new_block()
        elif tag in self.BLOCKS:
            self._new_block()
            if tag == "li":
                self.handle_data("- ")
        elif tag in ("td", "th"):
            self.handle_data(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self._skipping = max(0, self._skipping - 1)
        elif tag == "blockquote":
            self._quoting = max(0, self._quoting - 1)
            self._new_block()
        elif tag in self.BLOCKS:
            self._new_block()
            if tag == "p":
                self._new_line()

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            depth, text = self._lines[-1]
            self._lines[-1] = (depth, text + data)
