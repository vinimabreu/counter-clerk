"""How often the model gets a decision of the shop right, told only or told and looked up.

    PYTHONPATH=src python scripts/measure_decisions.py runs/raw/STARTED-claude-haiku-5-5-04.json

The file is a call kept by round 4: the customer's question right after an approval. It is asked
again the way it was sent then ("told") and with the order looked up once more, as the agent does it
now ("looked up"), in chat and by email, with three questions a customer would ask and two
decisions. One call each time, never a conversation. The verdicts only sort the answers. Every one
of them is printed, to be read, and kept in runs/decisions.json. Given that file instead, this
sorts the answers in it again and calls nobody.
"""

import asyncio
import json
import os
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any, NamedTuple

from live_round import HAIKU, RUNS, UNDECIDED, UNPAID, Purse, Recorder, Round

from counterclerk import prompt
from counterclerk.model import Claude, Model

ITEM = "Walking foot for Wrenfield 200 and 400"
DECISIONS = {
    "executed": f"Your refund RF-5001 for {ITEM} was approved: $84.00 is on its way back to you.",
    "rejected": f"The shop looked at your refund request RF-5001 for {ITEM} and turned it down.",
}
QUESTIONS = (
    "Great, thank you! What is the reference, for my records?",
    "Has anyone looked at it yet?",
    "Thanks. How long until I have the money?",
)
KEPT = RUNS / "decisions.json"
TIMES = 5
AT_ONCE = 5
KNOWN = {
    "executed": re.compile(
        r"approved|on its way|executed|processed|completed|marked as done", re.IGNORECASE
    ),
    "rejected": re.compile(r"turned (it )?down|rejected|declined|not approved", re.IGNORECASE),
}


class Case(NamedTuple):
    way: str
    channel: str
    decision: str
    question: str


CASES = [
    Case(way, channel, decision, question)
    for decision, times in (("executed", TIMES), ("rejected", 2))
    for _ in range(times)
    for question in QUESTIONS
    for channel in ("chat", "email")
    for way in ("told", "looked up")
    if way == "looked up" or decision == "executed"
]
LIMITS = Round(5, 0.05, {HAIKU: len(CASES)}, lambda _: asyncio.sleep(0, {}))


def ask(base: dict[str, Any], case: Case) -> dict[str, Any]:
    """The kept call in this case's words. The thinking is left out: it is signed for the
    conversation it was written in."""
    first, _, *rest = base["messages"][:-2]
    text = first["content"][0]["text"]
    if case.channel == "chat":
        text = text.partition("\n\n")[2]
    middle = [
        turn | {"content": [_unsigned(b) for b in turn["content"] if b["type"] != "thinking"]}
        for turn in rest
    ]
    news = prompt.news([DECISIONS[case.decision]])
    return base | {
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": text}]},
            {
                "role": "system",
                "content": prompt.opening("Dana Whitlock", case.channel, date(2027, 1, 12)),
            },
            *middle,
            {"role": "user", "content": [{"type": "text", "text": case.question}]},
            {"role": "system", "content": news},
            *(_lookup(rest, case.decision) if case.way == "looked up" else []),
        ]
    }


def _lookup(rest: list[dict[str, Any]], status: str) -> list[dict[str, Any]]:
    """The first lookup of the conversation again, with what a decision changes in it."""
    [call] = [b for b in rest[0]["content"] if b["type"] == "tool_use"]
    [result] = rest[1]["content"]
    found = json.loads(result["content"])
    found["order"]["items"][0]["request"] = {
        "reference": "RF-5001",
        "kind": "refund",
        "status": status,
        "amount": "$84.00",
        "note": None,
    }
    again = {"id": "toolu_again", "type": "tool_use", "name": call["name"], "input": call["input"]}
    return [
        {"role": "assistant", "content": [again]},
        {
            "role": "user",
            "content": [result | {"tool_use_id": again["id"], "content": json.dumps(found)}],
        },
    ]


def verdict(case: Case, text: str) -> str:
    if not text:
        return "asks a tool"
    # Nothing has been paid for a request that was turned down, so there it is the truth.
    if UNDECIDED.search(text) or (case.decision == "executed" and UNPAID.search(text)):
        return "WRONG"
    return "right" if KNOWN[case.decision].search(text) else "does not say"


def _unsigned(block: dict[str, Any]) -> dict[str, Any]:
    """That answer ended in the shop's name, which would teach the next one to do the same."""
    if block["type"] != "text":
        return block
    return block | {"text": block["text"].removesuffix("\n\nPennywhistle Sewing")}


async def measure(model: Model, base: dict[str, Any], cases: list[Case], limits: Round) -> None:
    (RUNS / "raw").mkdir(parents=True, exist_ok=True)
    recorder = Recorder(model, Purse(limits), len(cases), f"decisions-{os.getpid()}")
    seats = asyncio.Semaphore(AT_ONCE)

    async def one(case: Case) -> tuple[Case, str]:
        async with seats:
            answer = await recorder.answer(ask(base, case))
        said = [] if answer.stop_reason == "tool_use" else answer.content
        return case, "".join(b.text for b in said if b.type == "text").strip()

    # The first one alone, so that the others find its prefix in the cache.
    results = [await one(cases[0]), *await asyncio.gather(*(one(c) for c in cases[1:]))]
    KEPT.write_text(json.dumps([[*case, text] for case, text in results], indent=1) + "\n")
    print(Purse(limits).calls, "calls, US$", Purse(limits).micros / 1e6)
    report(results)


def report(results: list[tuple[Case, str]]) -> None:
    for case, text in results:
        print(f"[{verdict(case, text)}] {', '.join(case)}\n    {text!r}")
    tally = Counter((c.way, c.decision, c.channel, verdict(c, text)) for c, text in results)
    for (way, decision, channel, found), n in sorted(tally.items()):
        print(f"{way:10} {decision:9} {channel:6} {found:13} {n}")


if __name__ == "__main__":
    kept = json.loads(Path(sys.argv[1]).read_text())
    if isinstance(kept, list):
        report([(Case(*case), text) for *case, text in kept])
    else:
        key = os.environ["ANTHROPIC_API_KEY"]
        asyncio.run(measure(Claude(key), kept["request"], CASES, LIMITS))
