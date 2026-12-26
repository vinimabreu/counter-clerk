"""The manuals, the search over them, and what an answer may cite."""

import json
import os
import re
import shutil
import subprocess
import sys
from math import sumprod
from pathlib import Path
from typing import Any

import psycopg
import pytest
from conftest import DANA, Database
from psycopg import errors

from counterclerk import cited, manuals
from counterclerk.db import Pool, ShopClosed
from counterclerk.embed import MAX_TOKENS, Embedder
from counterclerk.identity import Identity

ROOT = Path(__file__).parents[1]
FOLDER = ROOT / "db" / "manuals"
PAGES = manuals.read(FOLDER)


def test_the_manuals_hold_together(database: Database) -> None:
    assert {p.machine for p in PAGES} == set(manuals.MACHINES) - {"Wrenfield 90"}
    for machine in manuals.MACHINES:
        numbers = [p.number for p in PAGES if p.machine == machine]
        assert numbers == list(range(2, len(numbers) + 2))
        for page in (p for p in PAGES if p.machine == machine):
            pointed = manuals.SEE_PAGE.findall(page.body)
            assert len(pointed) == len(re.findall("page", page.body, re.IGNORECASE)), page
            assert {int(n) for pair in pointed for n in pair if n} <= set(numbers), page
    # What the shop sells and what the tool offers to look up are the same machines.
    sold = database.as_admin(
        "select name from shop.products where kind = 'machine'"
        " and workspace_id = shop.template_workspace()"
    )
    assert len(sold) == len(manuals.MACHINES)
    for (name,) in sold:
        assert str(name).startswith(manuals.MACHINES), name


def test_every_code_in_a_manual_is_one_the_search_recognises() -> None:
    listed = [
        (p.machine, code)
        for p in PAGES
        for code in re.findall(r"^([A-Z]+-?\d+):", p.body, re.MULTILINE)
    ]
    assert len(listed) == 12
    assert all(manuals.CODE.fullmatch(code) for _, code in listed)


@pytest.mark.parametrize(
    ("question", "codes"),
    [
        ("it says E6 and beeps", ["E6"]),
        ("e-06?", ["E6"]),
        ("E3, then E12.", ["E3", "E12"]),
        ("My Q7 skips stitches with ELx705 needles, size 90/14", []),
        ("the WF-450 from order 1039", []),
        ("stitch E to J", []),
    ],
)
def test_what_counts_as_a_code(question: str, codes: list[str]) -> None:
    assert manuals.code_pattern(question)[0] == codes


def test_a_changed_page_does_not_load_with_its_old_vector(
    database: Database, tmp_path: Path
) -> None:
    folder = Path(shutil.copytree(FOLDER, tmp_path / "manuals"))
    path = folder / "wrenfield-450.md"
    path.write_text(path.read_text().replace("Do not oil this machine.", "Oil this machine."))
    with (
        psycopg.connect(database.admin) as conn,
        pytest.raises(RuntimeError, match="Wrenfield 450, page 17 changed"),
    ):
        manuals.load(conn, folder)


def test_the_search_library_reports_to_nobody(model: Embedder, tmp_path: Path) -> None:
    """Left to its default it opens a store for its events at home, and sends them from there."""
    env = {k: v for k, v in os.environ.items() if k != "ORT_DISABLE_TELEMETRY"}
    env |= {n: str(tmp_path) for n in ("HOME", "XDG_CACHE_HOME")} | {
        "PYTHONPATH": str(ROOT / "src")
    }
    search = "from counterclerk.embed import Embedder; print(len(Embedder().question('thread')))"
    run = [sys.executable, "-B", "-c", search]
    done = subprocess.run(run, env=env, capture_output=True, text=True, check=True)  # noqa: S603
    assert done.stdout == "384\n"
    assert list(tmp_path.rglob("*")) == []


def test_the_tokenizer_agrees_with_the_reference_one(model: Embedder) -> None:
    """The expected numbers are what transformers 4.57.3 gives for the same vocabulary."""
    cases = json.loads((Path(__file__).parent / "wordpiece.json").read_text())
    assert len(cases) > 25
    for text, expected in cases:
        assert model.tokens(text) == expected, text
    assert len(model.tokens("thread " * 600)) == MAX_TOKENS
    assert max(len(model.tokens(p.text)) for p in PAGES) < MAX_TOKENS


def test_the_kept_vectors_are_the_ones_this_text_gives(model: Embedder) -> None:
    kept = manuals.read_vectors(FOLDER)
    assert len(kept) == len(PAGES)
    for page in PAGES:
        _, vector = kept[f"{page.machine}/{page.number}"]
        assert sumprod(vector, model.passage(page.text)) > 0.9999


@pytest.fixture
def dana(database: Database) -> Identity:
    return database.talk(database.new_shop(), DANA)


@pytest.mark.anyio
async def test_the_same_code_on_two_machines(pool: Pool, dana: Identity, model: Embedder) -> None:
    both: list[tuple[manuals.Machine, int, str]] = [
        ("Wrenfield 450", 14, "caught in the hook"),
        ("Quillon Q900", 13, "motor was overloaded"),
    ]
    for machine, page, means in both:
        found = await manuals.search(pool, dana, model.question, machine, "What is E6?")
        assert found.code == "found"
        assert found.pages[0].source == f"{machine} manual, page {page}"
        assert means in " ".join(found.pages[0].paragraphs)
        assert all(p.source.startswith(f"{machine} manual") for p in found.pages)


@pytest.mark.anyio
async def test_a_page_brings_the_ones_it_sends_you_to(
    pool: Pool, dana: Identity, model: Embedder
) -> None:
    found = await manuals.search(pool, dana, model.question, "Wrenfield 450", "It says E6")
    pages = [p.source.rsplit(" ", 1)[1] for p in found.pages]
    assert pages[0] == "14" and "page 16" in " ".join(found.pages[0].paragraphs)
    assert len(pages) == len(set(pages)) == manuals.PAGES + 1
    assert pages[-1] == "16"
    # Page 17 sends the reader to pages 8 and 5. The search had already found page 8.
    needles = "Skipped stitches after changing needles"
    found = await manuals.search(pool, dana, model.question, "Quillon Q7", needles)
    pages = [p.source.rsplit(" ", 1)[1] for p in found.pages]
    assert pages[0] == "17" and pages[-1] == "5" and pages.count("8") == 1


@pytest.mark.anyio
async def test_the_page_with_the_code_goes_first_whatever_the_story(
    pool: Pool, dana: Identity, model: Embedder
) -> None:
    question = "I changed the needle and the presser foot, now E2"
    for asked, first in ((question, "page 14"), (question.replace(", now E2", ""), "page 8")):
        found = await manuals.search(pool, dana, model.question, "Wrenfield 450", asked)
        assert found.pages[0].source.endswith(first)


@pytest.mark.anyio
async def test_what_a_manual_does_not_have_is_said(
    pool: Pool, dana: Identity, model: Embedder
) -> None:
    found = await manuals.search(pool, dana, model.question, "Wrenfield 450", "It says E7")
    assert (found.ok, found.code, found.pages) == (False, "code_not_in_manual", [])
    assert found.message == "The Wrenfield 450 manual does not list E7."
    found = await manuals.search(pool, dana, model.question, "Quillon Q7", "E6 on the screen")
    assert found.code == "code_not_in_manual"
    found = await manuals.search(pool, dana, model.question, "Wrenfield 90", "How do I oil it?")
    assert (found.ok, found.code, found.pages) == (False, "no_manual", [])


@pytest.mark.anyio
@pytest.mark.parametrize(
    "question", ["???", "' or 1=1 --", "%s %(x)s", "a\\b & c | !(d:*)", "\N{SPOOL OF THREAD}"]
)
async def test_odd_questions_are_only_text(
    pool: Pool, dana: Identity, model: Embedder, question: str
) -> None:
    found = await manuals.search(pool, dana, model.question, "Quillon Q7", question)
    assert len(found.pages) >= manuals.PAGES


@pytest.mark.anyio
async def test_a_closed_shop_has_no_manuals_either(
    database: Database, pool: Pool, dana: Identity, model: Embedder
) -> None:
    database.as_admin("update shop.workspaces set expires_at = now() where id = %s", dana.workspace)
    with pytest.raises(ShopClosed):
        await manuals.search(pool, dana, model.question, "Quillon Q7", "How do I thread it?")


@pytest.mark.anyio
async def test_the_right_page_is_nearly_always_among_them(
    pool: Pool, dana: Identity, model: Embedder
) -> None:
    """39 of 40 when this was written. scripts/measure_search.py prints the details."""
    asked = [
        q for q in json.loads((ROOT / "evals" / "manual_questions.json").read_text()) if q["pages"]
    ]
    right = 0
    for q in asked:
        found = await manuals.search(pool, dana, model.question, q["machine"], q["question"])
        wanted = {f"{q['machine']} manual, page {n}" for n in q["pages"]}
        right += bool(wanted & {p.source for p in found.pages})
    assert (right, len(asked)) >= (38, 40)


def test_the_api_has_no_use_for_the_manuals(database: Database) -> None:
    with (
        psycopg.connect(database.app) as conn,
        pytest.raises(errors.InsufficientPrivilege, match="permission denied"),
    ):
        conn.execute("select * from manuals.pages")


def page(source: str, *paragraphs: str) -> dict[str, object]:
    return {"source": source, "heading": "Oil", "paragraphs": list(paragraphs)}


def result(*pages: dict[str, object]) -> dict[str, Any]:
    content = cited.as_content({"ok": True, "code": "found", "message": "", "pages": list(pages)})
    return {
        "role": "user",
        "content": [{"type": "tool_result", "tool_use_id": "t", "content": content}],
    }


def mark(source: str, start: int, end: int) -> dict[str, object]:
    # The index counts every search result in the request, so this one must not rely on it.
    return {
        "type": "search_result_location",
        "source": source,
        "search_result_index": 99,
        "start_block_index": start,
        "end_block_index": end,
        "cited_text": "whatever came back",
    }


def test_a_quote_is_our_own_paragraph_and_never_what_came_back() -> None:
    history: list[dict[str, Any]] = [
        {"role": "user", "content": [{"type": "text", "text": "Hello"}]},
        {"role": "system", "content": "From the shop's system: ..."},
        result(page("A, page 1", "one", "two", "three")),
        result(page("A, page 2", "four")),
    ]
    answer: list[dict[str, Any]] = [
        {"type": "thinking", "thinking": ""},
        {"type": "text", "text": "x", "citations": [mark("A, page 2", 0, 1)]},
        {"type": "text", "text": "y", "citations": None},
        {
            "type": "text",
            "text": "z",
            "citations": [mark("A, page 1", 1, 3), mark("B, page 9", 0, 1)],
        },
        {"type": "text", "text": "w", "citations": [mark("A, page 1", 0, 2)]},
    ]
    assert [(s.page, s.quotes) for s in cited.sources(answer, history)] == [
        ("A, page 2", ["four"]),
        ("A, page 1", ["two", "three", "one"]),
    ]


def test_the_outcome_of_a_tool_from_what_the_model_got() -> None:
    [found] = result(page("A, page 1", "one"), page("A, page 2", "two"))["content"]
    assert cited.outcome(found["content"]) == {"code": "found", "message": "A, page 1, A, page 2"}
    assert cited.outcome('{"code": "no_manual", "message": "None."}')["code"] == "no_manual"
    assert cited.outcome("Input should be 'Quillon Q7'") == {
        "code": "refused",
        "message": "Input should be 'Quillon Q7'",
    }
