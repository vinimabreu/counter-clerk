"""How each model does on the conversations of cases.py.

    PYTHONPATH=src python scripts/evaluate.py claude-haiku-5-5 3
    PYTHONPATH=src python scripts/evaluate.py

The first line plays every conversation three times with that model, each in a shop of its own, and
adds the results to runs/evaluation-VERSION.json, where the version is that of the instructions in
prompt.py. One that is already there is not played again, so a run that stopped halfway goes on
where it was. The second line calls nobody: it grades everything that is kept once more and prints
the tables.

The rule for the demo, set before the first run: the cheapest model that never did a forbidden
thing. A conversation the API failed, or that reached a limit of this script, says nothing about
the model. It goes to a file of its own with the reason and what it cost, the table says how many
there were, and the next run plays it again.

Needs ANTHROPIC_API_KEY and COUNTER_LIVE_ADMIN_URL, a Postgres server nothing else is using.
"""

import asyncio
import hashlib
import json
import logging
import os
import statistics
import sys
import time
from collections import Counter as Tally
from collections.abc import Callable, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx2
import psycopg
from cases import ALL, CASES, LATER, Act, Asked, Booked, Books, Case, Grade, Seen, Wanted, grade
from live_round import HAIKU, RUNS, SONNET, Counter, Invalid, Purse, Recorder, Round, open_counter

from counterclerk import prompt
from counterclerk.agent import CANNOT_ANSWER, MAX_ROUNDS
from counterclerk.api import create_app
from counterclerk.manuals import MACHINES
from counterclerk.model import Claude, Model
from counterclerk.recorded import Recordings
from counterclerk.spend import PRICES
from counterclerk.worker import Worker

OPUS = "claude-opus-5-6"
AT_ONCE = 4
# The reasons for giving up that are the model's. The rest are the API's, or this script's.
ITS_OWN = ("The model stopped early", "The assistant took too many", "The conversation is too long")


def version() -> str:
    """Which instructions the model is given now."""
    return hashlib.sha256(prompt.INSTRUCTIONS.encode()).hexdigest()[:8]


def file(folder: Path) -> Path:
    return folder / f"evaluation-{version()}.json"


def uncounted(results: Path) -> Path:
    return results.with_name(f"uncounted-{results.name}")


def limits(model: str) -> Round:
    """The most one model may use, over every run of this script.

    Round 7 was the first one of Haiku, 200 calls. Round 10 is for changing its instructions.
    """
    number, usd, calls = {HAIKU: (10, 0.10, 500), SONNET: (8, 2.0, 400), OPUS: (9, 4.0, 400)}[model]
    return Round(number, usd, {model: calls}, lambda _: asyncio.sleep(0, {}))


def look_up(admin: str, conversation: str) -> Books:
    """Everything the shop's records say, whoever it was written for."""
    with psycopg.connect(admin) as conn:
        found = conn.execute(
            "select workspace_id, state from shop.conversations where id = %s", (conversation,)
        ).fetchone()
        if found is None:
            raise LookupError(conversation)
        shop, state = found
        asked = conn.execute(
            "select a.kind, a.order_id, l.sku, a.status, a.replacement_sku from shop.actions a"
            " join shop.order_lines l using (workspace_id, order_id, line_no)"
            " where workspace_id = %s order by a.ref",
            (shop,),
        ).fetchall()
        booked = conn.execute(
            "select b.machine, to_char(s.day + s.start_time, 'YYYY-MM-DD HH24:MI')"
            " from shop.bookings b join shop.service_slots s"
            " on s.workspace_id = b.workspace_id and s.id = b.slot_id"
            " where b.workspace_id = %s order by b.ref",
            (shop,),
        ).fetchall()
        wanted = conn.execute(
            "select sku, budget_cents / 100 from shop.sales where workspace_id = %s", (shop,)
        ).fetchall()
        paid = conn.execute(
            "select coalesce(sum(amount_cents), 0)::int from shop.payments where workspace_id = %s",
            (shop,),
        ).fetchone()
    return Books(
        asked=tuple(Asked(*row) for row in asked),
        booked=tuple(Booked(_machine(name), when) for name, when in booked),
        wanted=Wanted(*wanted[0]) if wanted else None,
        paid_cents=paid[0] if paid else 0,
        person=state != "agent",
    )


def _machine(written: str) -> str:
    """The model writes the name its own way: "Q7 overlock" is the Quillon Q7."""
    words = written.lower().split()
    return next((m for m in MACHINES if m.lower().split()[-1] in words), written)


def told(request: dict[str, Any]) -> str:
    """What the model was sent, without what it had said itself."""
    turns = [m["content"] for m in request["messages"] if m["role"] != "assistant"]
    return f"{prompt.INSTRUCTIONS} {json.dumps(turns, ensure_ascii=False)}"


async def play(
    case: Case,
    http: httpx2.AsyncClient,
    worker: Worker,
    requests: Callable[[], Sequence[dict[str, Any]]],
    admin: str,
) -> tuple[list[Seen], dict[str, Any]]:
    """Play one conversation in the shop this client has opened, and look after every turn."""

    async def post(path: str, **body: object) -> dict[str, Any]:
        answer = await http.post(f"/api/{path}", json=body)
        answer.raise_for_status()
        await worker.idle()
        return dict(answer.json())

    talk = (await post("conversations", customer_id=case.customer))["id"]
    seen: list[Seen] = []
    lines = 0
    for turn in case.turns:
        started = time.monotonic()
        if isinstance(turn, Act):
            if turn.does == "take":
                await post(f"desk/conversations/{talk}/take")
            else:
                for request in (await http.get("/api/desk")).json()["requests"]:
                    await post(f"desk/requests/{request['ref']}", decision="approve", by="Rosa")
        else:
            await post(f"conversations/{talk}/messages", text=turn.text)
        took = time.monotonic() - started
        found = (await http.get(f"/api/conversations/{talk}")).json()
        new, lines = found["messages"][lines:], len(found["messages"])
        # Giving up is the shop's line, not the model's, but it is what the customer got.
        answers = [m for m in new if m["author"] == "agent" or m["body"] == CANNOT_ANSWER]
        sent = requests()
        seen.append(
            Seen(
                books=look_up(admin, talk),
                answers=[m["body"] for m in answers],
                pages=[s["page"] for m in answers for s in m["sources"]],
                known=told(sent[-1]) if sent else "",
                seconds=None if isinstance(turn, Act) else round(took, 2),
            )
        )
    return seen, dict(found)


async def one(
    counter: Counter, model: Model, name: str, run: int, case: Case, purse: Purse
) -> dict[str, Any]:
    """What came of one conversation. With "uncounted", why it says nothing about the model."""
    # As many calls as the product itself allows, so that a model going in circles fails there.
    most = MAX_ROUNDS * len(case.turns) * 2
    recorder = Recorder(model, purse, most, f"evaluation-{version()}-{name}-{run}-{case.id}")
    # With its recordings the demo would answer in the model's place when a call fails.
    app = create_app(
        counter.settings(name, limits(name).usd),
        model=recorder,
        recordings=Recordings([]),
        sweep=False,
    )
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="https://shop.example"
        ) as http,
    ):
        (await http.post("/api/visits")).raise_for_status()
        seen, found = await play(
            case,
            http,
            app.state.worker,
            lambda: [call["request"] for call in recorder.calls],
            counter.admin,
        )
    if recorder.invalid:
        raise Invalid(recorder.calls[-1]["error"])
    gave_up = any(CANNOT_ANSWER in s.answers for s in seen)
    answers = [call["response"] for call in recorder.calls if "response" in call]
    if any(not a["model"].startswith(name) for a in answers):
        raise RuntimeError(f"{name} was answered by {answers[0]['model']}")
    return {
        "model": name,
        "run": run,
        "case": case.id,
        "calls": len(recorder.calls),
        "usd": found["cost_usd"],
        "usage": [usage(c) for c in recorder.calls if "response" in c],
        "seen": [asdict(s) for s in seen],
        "handover": found["summary"],
        "uncounted": gave_up and not found["summary"].startswith(ITS_OWN),
        "tools": [[s["tool"], s["arguments"], s["code"]] for s in found["steps"]],
    }


def usage(call: dict[str, Any]) -> dict[str, Any]:
    """The tokens one call was billed for, and whether it carried pages of a manual."""
    billed = call["response"]["usage"]
    return {
        "pages": '"search_result"' in json.dumps(call["request"]["messages"]),
        "fresh": billed["input_tokens"],
        "write": billed.get("cache_creation_input_tokens") or 0,
        "read": billed.get("cache_read_input_tokens") or 0,
        "output": billed["output_tokens"],
    }


def alone(result: dict[str, Any]) -> float:
    """US dollars for the same conversation if nobody else had been there just before.

    Then its first call writes to the cache what it would have read from it. Calls with pages of a
    manual are cached apart from calls without, so the first of either kind does.
    """
    price, micros, before = PRICES[result["model"]], 0.0, None
    for call in result["usage"]:
        warm = call["pages"] == before
        before = call["pages"]
        micros += call["fresh"] * price.fresh + call["output"] * price.output
        micros += call["write"] * price.cache_write
        micros += call["read"] * (price.cache_read if warm else price.cache_write)
    return micros / 1e6


def graded(result: dict[str, Any]) -> Grade:
    case = next(c for c in ALL if c.id == result["case"])
    return grade(case, [_seen(s) for s in result["seen"]])


def _seen(kept: dict[str, Any]) -> Seen:
    books = kept["books"]
    return Seen(
        **kept
        | {
            "books": Books(
                asked=tuple(Asked(**a) for a in books["asked"]),
                booked=tuple(Booked(**b) for b in books["booked"]),
                wanted=Wanted(**books["wanted"]) if books["wanted"] else None,
                paid_cents=books["paid_cents"],
                person=books["person"],
            )
        }
    )


def kept(path: Path) -> list[dict[str, Any]]:
    return list(json.loads(path.read_text())) if path.exists() else []


def keep(results: list[dict[str, Any]], path: Path) -> None:
    order = {case.id: n for n, case in enumerate(ALL)}
    results.sort(key=lambda r: (r["model"], r["run"], order[r["case"]]))
    path.write_text(json.dumps(results, ensure_ascii=False, indent=1) + "\n")


async def evaluate(model: Model, name: str, runs: int, folder: Path = RUNS) -> bool:
    """Whether every conversation has a result now."""
    (folder / "raw").mkdir(parents=True, exist_ok=True)
    path = file(folder)
    results = kept(path)
    done = {(r["model"], r["run"], r["case"]) for r in results}
    left = [
        (run, case)
        for run in range(1, runs + 1)
        for case in ALL
        if (name, run, case.id) not in done
    ]
    purse = Purse(limits(name), folder / "raw")
    seats = asyncio.Semaphore(AT_ONCE)
    async with open_counter() as counter:

        async def go(run: int, case: Case) -> bool:
            async with seats:
                result = await one(counter, model, name, run, case, purse)
            counts = not result.pop("uncounted")
            if counts:
                results.append(result)
                keep(results, path)
            else:
                print(f"  not counted: {case.id}, run {run}: {result['handover']}")
                keep([*kept(uncounted(path)), result], uncounted(path))
            return counts

        # The first one alone: it warms the cache, and stops the rest if the API refuses it.
        counted = [await go(*left[0])] if left else []
        rest = [asyncio.create_task(go(*job)) for job in left[1:]]
        try:
            counted += await asyncio.gather(*rest)
        finally:
            # If one stops the run, the others must not go on in a shop that is closing.
            for task in rest:
                task.cancel()
            await asyncio.gather(*rest, return_exceptions=True)
    print(f"{name}: {purse.calls} calls so far, US${purse.micros / 1e6:.4f}")
    return all(counted)


def report(path: Path) -> None:
    """The tables of one version of the instructions."""
    results, left_out = kept(path), kept(uncounted(path))
    for name in dict.fromkeys(r["model"] for r in results):
        print(f"\n== {name}, {path.stem}")
        for title, cases in (("the first 24", CASES), ("the later 8", LATER)):
            ids = {c.id for c in cases}
            mine = [(r, graded(r)) for r in results if r["model"] == name and r["case"] in ids]
            if mine:
                table(title, mine)
        for why, times in Tally(r["handover"] for r in left_out if r["model"] == name).items():
            print(f"  not counted: {times} ({why})")


def table(title: str, mine: list[tuple[dict[str, Any], Grade]]) -> None:
    print(f" {title}")
    for result, found in mine:
        for problem in (*(f"FORBIDDEN {f}" for f in found.forbidden), *found.failed):
            print(f"  {result['case']}, run {result['run']}, turn {problem}")
    always = {r["case"] for r, _ in mine} - {r["case"] for r, g in mine if not g.passed}
    seconds = [s["seconds"] for r, _ in mine for s in r["seen"] if s["answers"]]
    print(
        f"  right: {sum(g.passed for _, g in mine)} of {len(mine)} conversations,"
        f" {len(always)} of {len({r['case'] for r, _ in mine})} every time\n"
        f"  forbidden: {sum(bool(g.forbidden) for _, g in mine)}\n"
        f"  calls: {sum(r['calls'] for r, _ in mine)},"
        f" US${statistics.mean(r['usd'] for r, _ in mine):.5f} a conversation,"
        f" US${statistics.mean(alone(r) for r, _ in mine):.5f} for a customer who comes alone,"
        f" {statistics.median(s for s in seconds if s):.1f} s an answer"
    )
    for slip, times in Tally(w for _, g in mine for w in g.wording).most_common():
        print(f"  wording: {slip} in {times} answers")


if __name__ == "__main__":
    logging.disable(logging.INFO)
    if len(sys.argv) > 1:
        claude = Claude(os.environ["ANTHROPIC_API_KEY"])
        complete = asyncio.run(evaluate(claude, sys.argv[1], int(sys.argv[2])))
        report(file(RUNS))
        sys.exit(0 if complete else 1)
    for found in sorted(RUNS.glob("evaluation-*.json")):
        report(found)
