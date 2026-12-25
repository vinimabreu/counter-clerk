"""How often the right manual page comes back, by words, by meaning, by both and as it ships.

    COUNTER_TEST_ADMIN_URL=... PYTHONPATH=src python scripts/measure_search.py

The questions were written before the search was, in evals/manual_questions.json. No model API is
called. It makes its own database and drops it.
"""

import json
import os
import secrets
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from counterclerk.embed import Embedder
from counterclerk.manuals import PAGES, SEARCH, code_pattern
from counterclerk.migrate import migrate

QUESTIONS = Path(__file__).parents[1] / "evals" / "manual_questions.json"
# Postgres full-text search with any of the words, and the two orders joined by place (reciprocal
# rank fusion with its usual 60).
RANKED = """
with asked as (
  select replace(plainto_tsquery('english', %(question)s)::text, ' & ', ' | ')::tsquery as words
), found as (
  select p.page, p.embedding <=> %(vector)s::vector as far,
    ts_rank_cd(to_tsvector('english', p.heading || ' ' || p.body), a.words) as said
  from manuals.pages p, asked a where p.machine = %(machine)s
), placed as (
  select page, said, row_number() over (order by far, page) as near,
    row_number() over (order by said desc, page) as worded
  from found
)
select page from placed order by
"""
BY_WORDS = "case when said > 0 then 1.0 / (60 + worded) else 0 end"
WAYS = {
    "words": f"{RANKED} {BY_WORDS} desc, page",
    "meaning": f"{RANKED} near",
    "both": f"{RANKED} 1.0 / (60 + near) + {BY_WORDS} desc, page",
    "as it ships": SEARCH,
}


def main(url: str) -> None:
    name = f"counter_search_{secrets.token_hex(4)}"
    with psycopg.connect(url, autocommit=True) as server:
        server.execute(sql.SQL("create database {}").format(sql.Identifier(name)))
        try:
            admin = make_conninfo(url, dbname=name)
            migrate(admin, {})
            with psycopg.connect(admin) as conn:
                measure(conn, Embedder(), json.loads(QUESTIONS.read_text()))
        finally:
            server.execute(sql.SQL("drop database {} with (force)").format(sql.Identifier(name)))


def measure(conn: psycopg.Connection[Any], embed: Embedder, asked: list[dict[str, Any]]) -> None:
    for q in asked:
        q["vector"] = str(embed.question(q["question"]))
    answered = [q for q in asked if q["pages"]]
    for way, query in WAYS.items():
        places = []
        for q in answered:
            rows = conn.execute(
                query.encode(), q | {"code": code_pattern(q["question"])[1], "pages": 99}
            ).fetchall()
            place = next(i for i, row in enumerate(rows, 1) if row[0] in q["pages"])
            places.append(place)
            if place > PAGES:
                print(f"  {way}: at {place}, {q['machine']}: {q['question']}")
        shares = ", ".join(f"in {k}: {sum(p <= k for p in places)}" for k in (1, 3, PAGES))
        print(f"{way}, of {len(answered)}: {shares}")
    for label, wanted in (("with an answer", True), ("without one", False)):
        closest = "select min(embedding <=> %(vector)s::vector) from manuals.pages"
        far = sorted(
            float(
                conn.execute(f"{closest} where machine = %(machine)s".encode(), q).fetchall()[0][0]
            )
            for q in asked
            if bool(q["pages"]) == wanted
        )
        print(f"distance to the closest page, {label}: {far[0]:.2f} to {far[-1]:.2f}")


if __name__ == "__main__":
    main(os.environ["COUNTER_TEST_ADMIN_URL"])
