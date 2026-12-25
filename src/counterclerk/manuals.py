"""The machine manuals: reading the files, putting them in the database and searching them."""

import asyncio
import base64
import hashlib
import json
import re
from array import array
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, get_args

import psycopg
from pydantic import BaseModel

from counterclerk.db import Pool, on_behalf_of
from counterclerk.identity import Identity
from counterclerk.shop import Outcome

# Every machine the shop sells, with a manual or without. Leaving out the one that has none would
# invite the model to look in another machine's.
type Machine = Literal[
    "Wrenfield 90", "Wrenfield 210", "Wrenfield 450", "Quillon Q7", "Quillon Q900"
]
MACHINES: tuple[str, ...] = get_args(Machine.__value__)
PAGES = 4
# The messages these manuals list are all an E and a number. A test holds them to it.
CODE = re.compile(r"\bE-?(\d{1,2})\b", re.IGNORECASE)
SEE_PAGE = re.compile(r"\bpages? (\d+)(?: and (\d+))?", re.IGNORECASE)

type Embed = Callable[[str], list[float]]


@dataclass(frozen=True)
class Page:
    machine: str
    number: int
    heading: str
    body: str

    @property
    def text(self) -> str:
        return f"{self.heading}\n{self.body}"

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()


class ManualPage(BaseModel):
    source: str
    heading: str
    paragraphs: list[str]


class ManualOutcome(Outcome):
    pages: list[ManualPage] = []


def read(folder: Path) -> list[Page]:
    """One `# Machine` per file, and one `## number heading` per page."""
    pages = []
    for path in sorted(folder.glob("*.md")):
        title, *sections = path.read_text(encoding="utf-8").split("\n## ")
        machine = title.removeprefix("# ").strip()
        if machine not in MACHINES:
            raise ValueError(f"{path.name} is for a machine the shop does not sell: {machine}")
        for section in sections:
            heading, body = section.split("\n", 1)
            number, heading = heading.split(" ", 1)
            pages.append(Page(machine, int(number), heading, body.strip()))
    return pages


def write_vectors(folder: Path, passage: Embed) -> None:
    """Kept next to the text, so that setting up a database does not need the model."""
    rows = {}
    for page in read(folder):
        packed = base64.b64encode(array("f", passage(page.text)).tobytes()).decode()
        rows[f"{page.machine}/{page.number}"] = [page.digest, packed]
    lines = ",\n".join(f"{json.dumps(k)}: {json.dumps(v)}" for k, v in rows.items())
    (folder / "vectors.json").write_text("{\n" + lines + "\n}\n")


def read_vectors(folder: Path) -> dict[str, tuple[str, list[float]]]:
    kept = json.loads((folder / "vectors.json").read_text())
    return {
        name: (digest, array("f", base64.b64decode(packed)).tolist())
        for name, (digest, packed) in kept.items()
    }


def load(conn: psycopg.Connection[Any], folder: Path) -> None:
    pages, vectors = read(folder), read_vectors(folder)
    rows = []
    for page in pages:
        digest, vector = vectors.get(f"{page.machine}/{page.number}", ("", []))
        if digest != page.digest:
            raise RuntimeError(
                f"{page.machine}, page {page.number} changed: run scripts/embed_manuals.py"
            )
        rows.append((page.machine, page.number, page.heading, page.body, str(vector)))
    conn.execute("delete from manuals.pages")
    with conn.cursor() as cursor:
        cursor.executemany(
            "insert into manuals.pages (machine, page, heading, body, embedding)"
            " values (%s, %s, %s, %s, %s::vector)",
            rows,
        )


# One manual's pages, closest in meaning first. A page that lists the code the customer read out
# goes ahead of all, and when none does, the manual does not have that code: something meaning
# alone cannot tell. There is no index: it is a scan of one manual, and exact.
SEARCH = """
select page, heading, body, coalesce(body ~* %(code)s, false) as has_code
from manuals.pages where machine = %(machine)s
order by has_code desc, embedding <=> %(vector)s::vector, page
limit %(pages)s
"""


def code_pattern(question: str) -> tuple[list[str], str | None]:
    """The codes in a question, and a Postgres pattern for any of them. Only digits go into it."""
    numbers = [str(int(number)) for number in CODE.findall(question)]
    pattern = rf"\mE({'|'.join(numbers)})\M" if numbers else None
    return [f"E{number}" for number in numbers], pattern


async def search(
    pool: Pool, who: Identity, embed: Embed, machine: Machine, question: str
) -> ManualOutcome:
    codes, pattern = code_pattern(question)
    vector = await asyncio.to_thread(embed, question)
    async with on_behalf_of(pool, who) as (conn, _):
        cursor = await conn.execute(
            SEARCH,
            {
                "vector": str(vector),
                "code": pattern,
                "machine": machine,
                "pages": PAGES,
            },
        )
        rows = await cursor.fetchall()
        if rows:
            # "Clean the hook as page 16 shows" is no answer without page 16.
            seen = [int(n) for pair in SEE_PAGE.findall(rows[0]["body"]) for n in pair if n]
            cursor = await conn.execute(
                "select page, heading, body from manuals.pages"
                " where machine = %s and page = any(%s) and page <> all(%s) order by page",
                (machine, seen, [row["page"] for row in rows]),
            )
            rows += await cursor.fetchall()
    if not rows:
        return ManualOutcome(
            ok=False,
            code="no_manual",
            message=f"The shop has no manual for the {machine}. Another machine's does not apply.",
        )
    if codes and not rows[0]["has_code"]:
        return ManualOutcome(
            ok=False,
            code="code_not_in_manual",
            message=f"The {machine} manual does not list {' or '.join(codes)}.",
        )
    return ManualOutcome(
        ok=True,
        code="found",
        message="The closest pages, best first. They may not answer the question.",
        pages=[
            ManualPage(
                source=f"{machine} manual, page {row['page']}",
                heading=row["heading"],
                paragraphs=row["body"].split("\n"),
            )
            for row in rows
        ],
    )
