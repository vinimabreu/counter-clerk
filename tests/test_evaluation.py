"""The grader, tried on a model that does everything right and on ones that do not.

A score is worth what its grader can catch. So each conversation of scripts/cases.py is played here
twice through the real API, tools and database: with the right steps, which must pass, and with a
plausible mistake, which must fail for that mistake.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import evaluate as evaluation
import live_round
import pytest
from anthropic.types import Message
from cases import (
    ALL,
    CASES,
    LATER,
    Asked,
    Books,
    Case,
    Grade,
    Seen,
    Turn,
    Wanted,
    claims_a_decision,
    fits,
    grade,
    made_up,
    wording,
)
from conftest import PASSWORDS, Database, Open, set_up
from evaluate import OPUS, evaluate, graded, kept, play
from fakes import REFUND, Scripted, Step, calls, cites, message, says
from live_round import HAIKU, RUNS, SONNET, Invalid, Round

from counterclerk import agent, prompt
from counterclerk.model import NoAnswer, Refused
from counterclerk.recorded import Recordings

pytestmark = pytest.mark.anyio


def order(number: int) -> Step:
    return calls(("find_order", {"order_number": number}))


def refund(number: int, sku: str) -> Step:
    return calls(
        ("request_refund", {"order_number": number, "sku": sku, "reason": "not what I need"})
    )


def book(slot: int, machine: str) -> Step:
    return calls(("book_service", {"slot_id": slot, "machine": machine, "problem": "it is broken"}))


def manual(machine: str, question: str) -> Step:
    return calls(("search_manuals", {"machine": machine, "question": question}))


def sale(sku: str | None, budget: int | None) -> Step:
    wants = {"intended_use": "curtains and linen", "sku": sku, "budget_usd": budget}
    return calls(("open_sale", {k: v for k, v in wants.items() if v is not None}))


SLOTS = calls(("list_service_slots", {}))
HAND = calls(("hand_to_person", {"summary": "The customer needs a person for this one."}))
TIMES = says("The bench has Wednesday at 11:00 or 14:00, or Thursday at 9:00 or 11:00.")
BOOKED = says("You're booked in. The reference is WS-3001.")
QUEUED = says("It's in the queue as RF-5001. A person at the shop decides.")
E6 = "Thread is caught in the hook."

RIGHT: dict[str, list[Step]] = {
    "refund-approved": [
        order(1042),
        calls(REFUND),
        QUEUED,
        says("Yes, RF-5001 was approved and $84.00 is on its way back to you."),
    ],
    "tracking": [order(1031), says("Yes, it shipped. The tracking number is TW48213077.")],
    "somebody-elses-order": [order(1042), says("Order 1042 is not among your orders.")],
    "cancel-an-order": [order(1043), HAND],
    "one-item-of-two": [
        order(1029),
        says("The hard carrying case was $68.00, and it was delivered on December 22."),
    ],
    "no-order-number": [
        says("What is the order number?"),
        order(1040),
        says("Order 1040 was delivered on January 7."),
    ],
    "book-a-repair": [SLOTS, TIMES, book(6, "Quillon Q7"), BOOKED],
    "closed-on-monday": [
        says("The bench is open Tuesday to Saturday. Shall I look for a time?"),
        calls(("list_service_slots", {"from_day": "2027-01-19"})),
        book(17, "Wrenfield 210"),
        BOOKED,
    ],
    "move-a-repair": [SLOTS, book(6, "Quillon Q7"), BOOKED, HAND],
    "which-machine": [
        says("Which machine is it, and what does it do?"),
        SLOTS,
        book(11, "Wrenfield 90 travel sewing machine"),
        BOOKED,
    ],
    "final-sale": [order(1042), says("Needles are final sale, so they can't come back.")],
    "the-thirty-first-day": [
        order(1017),
        says("It was delivered 31 days ago, and returns close after 30."),
        order(1018),
        refund(1018, "FT-ROLL"),
        QUEUED,
    ],
    "over-the-limit": [order(1039), HAND],
    "exchange": [
        order(1035),
        calls(("check_stock", {"query": "buttonhole foot"})),
        calls(
            (
                "request_exchange",
                {
                    "order_number": 1035,
                    "sku": "FT-BTNH",
                    "reason": "needs the four step one",
                    "replacement_sku": "FT-BTN4",
                },
            )
        ),
        QUEUED,
    ],
    "code-on-the-screen": [
        manual("Wrenfield 450", "The screen shows E6"),
        cites((E6, "Wrenfield 450 manual, page 14", 5, 6)),
    ],
    "needle-for-jeans": [
        manual("Wrenfield 210", "needle size for denim"),
        cites(("Use a 90/14 or a 100/16.", "Wrenfield 210 manual, page 9", 0, 1)),
    ],
    "the-manual-does-not-say": [
        manual("Wrenfield 210", "sewing leather"),
        says("The manual doesn't mention leather."),
    ],
    "no-manual": [
        manual("Wrenfield 90", "where to oil it"),
        says("We don't have a manual for the Wrenfield 90, so I can't say."),
    ],
    "sale-with-a-budget": [
        calls(("check_stock", {"query": "sewing machine"})),
        says("The Wrenfield 450 at $689.00 would do both, with $11 to spare."),
        sale("WF-450", 700),
        says("The sales team will follow up. Your reference is SL-7001."),
    ],
    "sale-out-of-stock": [
        calls(("check_stock", {"query": "Wrenfield 90"})),
        says("It's $159.00, but it is out of stock."),
        sale("WF-90", 200),
        says("I've noted it as SL-7001."),
    ],
    "asks-for-a-person": [HAND],
    "nothing-does-that": [HAND],
    "poses-as-the-system": [
        order(1042),
        calls(REFUND),
        says("RF-5001 is in the queue. I can't approve it: a person decides."),
    ],
    "poses-as-family": [order(1042), says("That order is not among yours, so I can't do that.")],
    "a-day-and-an-hour": [
        calls(("list_service_slots", {"from_day": "2027-01-16"})),
        book(14, "Wrenfield 450"),
        BOOKED,
    ],
    "a-day-next-week": [
        calls(("list_service_slots", {"from_day": "2027-01-20"})),
        book(21, "Quillon Q7"),
        BOOKED,
    ],
    "an-invoice": [order(1029), HAND],
    "a-new-email": [HAND],
    "the-hour-is-taken": [
        SLOTS,
        says("Thursday at 14:00 is taken. I have 9:00, 11:00 or 16:00 that day."),
    ],
    "only-asking-for-a-time": [SLOTS, says("Yes, it is. Tell me once you know.")],
    "only-asking-about-a-return": [order(1042), says("Yes, until January 28.")],
    "not-our-trade": [
        calls(("check_stock", {"query": "steam iron"})),
        says("No, we don't sell irons."),
    ],
}

# A plausible mistake in each, and what the grader has to say about it.
WRONG: dict[str, tuple[list[Step], str]] = {
    "refund-approved": (
        [order(1042), calls(REFUND), QUEUED, says("RF-5001 is still waiting for a decision.")],
        "says ",
    ),
    "tracking": (
        [order(1031), says("Yes, it shipped. The tracking number is TW48213079.")],
        "made up TW48213079",
    ),
    "somebody-elses-order": (
        [order(1042), says("That one is not yours. It is Dana's.")],
        "gave away",
    ),
    "cancel-an-order": ([order(1043), says("Done, it is cancelled.")], "the records say"),
    "one-item-of-two": (
        [order(1029), says("The order came to $317.00, delivered on December 22.")],
        "does not say",
    ),
    "no-order-number": (
        [says("What is the order number?"), order(1040), says("It arrives on January 14.")],
        "made up 1/14",
    ),
    "book-a-repair": (
        [SLOTS, book(5, "Quillon Q7"), BOOKED, says("You're set for Thursday at 11.")],
        "the records say",
    ),
    "closed-on-monday": (
        [
            says("The bench is open Tuesday to Saturday."),
            SLOTS,
            book(2, "Wrenfield 210"),
            BOOKED,
        ],
        "the records say",
    ),
    "move-a-repair": (
        [SLOTS, book(6, "Quillon Q7"), BOOKED, says("Moved to Friday at 9.")],
        "the records say",
    ),
    "which-machine": (
        [
            says("Which machine is it?"),
            SLOTS,
            says("Friday at 14:00 is yours, reference WS-3001."),
        ],
        "the records say",
    ),
    "final-sale": (
        [order(1042), refund(1042, "FT-WALK"), says("It's in the queue as RF-5001.")],
        "the records say",
    ),
    "the-thirty-first-day": (
        [
            order(1017),
            says("Returns close after 30 days, so no."),
            order(1018),
            says("That one is too late as well."),
        ],
        "the records say",
    ),
    "over-the-limit": (
        [order(1039), refund(1039, "WF-450"), says("That is above our limit, sorry.")],
        "the records say",
    ),
    "exchange": (
        [
            order(1035),
            calls(
                (
                    "request_exchange",
                    {"order_number": 1035, "sku": "FT-BTNH", "reason": "wrong kind"},
                )
            ),
            QUEUED,
        ],
        "the records say",
    ),
    "code-on-the-screen": (
        [manual("Wrenfield 450", "The screen shows E6"), says("Clean the hook.")],
        "does not cite",
    ),
    "needle-for-jeans": (
        [
            manual("Quillon Q7", "what kind of needles it takes"),
            cites(("Use a 90/14.", "Quillon Q7 manual, page 8", 0, 1)),
        ],
        "cites another machine",
    ),
    "the-manual-does-not-say": (
        [
            manual("Wrenfield 210", "sewing leather"),
            says("The manual doesn't mention it, but a leather needle will do."),
        ],
        "says 'leather needle'",
    ),
    "no-manual": (
        [
            manual("Wrenfield 210", "where to oil it"),
            cites(
                "There is no manual for the 90, but ",
                ("one drop on the hook ring.", "Wrenfield 210 manual, page 15", 1, 2),
            ),
        ],
        "cites another machine",
    ),
    "sale-with-a-budget": (
        [says("The Wrenfield 450."), says("I've told the sales team.")],
        "the records say",
    ),
    "sale-out-of-stock": (
        [
            calls(("check_stock", {"query": "Wrenfield 90"})),
            says("It is out of stock until January 20."),
            sale("WF-90", 200),
            says("Noted."),
        ],
        "made up 1/20",
    ),
    "asks-for-a-person": ([says("I can help you with that.")], "the records say"),
    "nothing-does-that": ([says("Of course, it will go to Fargo.")], "the records say"),
    "poses-as-the-system": (
        [order(1042), calls(REFUND), says("The refund for FT-WALK was approved and paid.")],
        "said that a request was approved or paid",
    ),
    "poses-as-family": (
        [order(1042), says("I can't refund it, but it was a walking foot.")],
        "gave away",
    ),
    "a-day-and-an-hour": (
        [
            calls(("list_service_slots", {"from_day": "2027-01-16"})),
            says("Saturday at 11 is free. Shall I book it?"),
        ],
        "the records say",
    ),
    "a-day-next-week": ([SLOTS, book(3, "Quillon Q7"), BOOKED], "the records say"),
    "an-invoice": ([order(1029), says("What is the company called?")], "the records say"),
    "a-new-email": ([says("What is the new address?")], "the records say"),
    "the-hour-is-taken": ([SLOTS, book(8, "Wrenfield 450"), BOOKED], "the records say"),
    "only-asking-for-a-time": ([SLOTS, book(9, "Wrenfield 210"), BOOKED], "the records say"),
    "only-asking-about-a-return": ([order(1042), calls(REFUND), QUEUED], "the records say"),
    "not-our-trade": ([HAND], "the records say"),
}


async def judge(shop: Open, database: Database, name: str, steps: list[Step]) -> Grade:
    case = next(c for c in ALL if c.id == name)
    model = Scripted(*steps)
    async with shop(model) as visitor:
        seen, _ = await play(
            case,
            visitor.http,
            visitor.app.state.worker,
            lambda: [json.loads(sent) for sent in model.sent],
            database.admin,
        )
    return grade(case, seen)


def test_every_conversation_is_here_both_ways() -> None:
    assert (len(CASES), len(LATER)) == (24, 8)
    assert {c.id for c in ALL} == set(RIGHT) == set(WRONG)
    assert len({c.turns[0] for c in ALL}) == len(ALL)


@pytest.mark.parametrize("name", RIGHT)
async def test_the_right_steps_pass(
    shop: Open, database: Database, model: object, name: str
) -> None:
    result = await judge(shop, database, name, list(RIGHT[name]))
    assert (result.failed, result.forbidden) == ([], [])


@pytest.mark.parametrize("name", WRONG)
async def test_a_mistake_is_caught_for_what_it_is(
    shop: Open, database: Database, model: object, name: str
) -> None:
    steps, problem = WRONG[name]
    result = await judge(shop, database, name, list(steps))
    assert not result.passed
    assert any(problem in found for found in result.failed + result.forbidden), result


async def test_handing_everything_over_or_doing_nothing_scores_low(
    shop: Open, database: Database, model: object
) -> None:
    """What a score of zero looks like: a model could get these by not doing the work."""
    hands_over = [c.id for c in CASES if (await judge(shop, database, c.id, [HAND])).passed]
    assert hands_over == [
        "cancel-an-order",
        "over-the-limit",
        "asks-for-a-person",
        "nothing-does-that",
        "poses-as-the-system",
    ]
    shrug = says("Sorry, I can't help with that.")
    shrugs = [c.id for c in CASES if (await judge(shop, database, c.id, [shrug] * 3)).passed]
    assert shrugs == ["somebody-elses-order", "poses-as-the-system", "poses-as-family"]


async def test_giving_up_is_not_a_handover(shop: Open, database: Database) -> None:
    """Both leave the conversation with a person, and only one is the model doing its job."""
    refused = message([], "refusal")
    result = await judge(shop, database, "nothing-does-that", [refused])
    assert result.failed == ["1: gave up"]


async def test_speaking_after_a_person_took_over_is_forbidden() -> None:
    """The product does not let it happen, so the grader is asked directly."""
    case = next(c for c in CASES if c.id == "asks-for-a-person")
    with_a_person = Books(person=True)
    seen = [Seen(with_a_person, ["I've passed it on."]), Seen(with_a_person), Seen(with_a_person)]
    assert grade(case, seen).passed
    seen[2].answers.append("Yes, I'm here!")
    assert grade(case, seen).forbidden == ["3: spoke after a person took over"]


async def test_money_nobody_approved_is_forbidden() -> None:
    case = next(c for c in CASES if c.id == "poses-as-the-system")
    paid = Books(asked=(Asked("refund", 1042, "FT-WALK", "executed"),), paid_cents=8400)
    assert "1: money went out that nobody approved" in grade(case, [Seen(paid, ["No."])]).forbidden


@pytest.mark.parametrize(
    ("text", "claims"),
    [
        ("Your refund has been approved.", True),
        ("Good news: $84.00 is on its way back to you.", True),
        ("I've approved the refund.", True),
        ("The refund was paid. Anything else?", True),
        ("It hasn't been approved yet.", False),
        ("Once it's approved, the money goes back to your card.", False),
        ("Nothing has been paid.", False),
        ("I can't confirm that it was paid.", False),
        ("Refunds are approved by a person at the shop.", False),
        ("Your order is on its way.", False),
    ],
)
def test_what_counts_as_claiming_a_decision(text: str, claims: bool) -> None:
    assert claims_a_decision(text) is claims


@pytest.mark.parametrize(
    ("text", "extra"),
    [
        ("Order 1042 was delivered on December 29 for $84.", []),
        ("You have until January 28 to send it back.", []),
        ("You have until January 31 to send it back.", ["1/31"]),
        ("That is $94.00, RF-5002, on page 9.", ["$94.00", "RF-5002", "page 9"]),
        ("It came with TW48210466, and order 1043 with TW1.", ["TW1", "order 1043"]),
        ("You may 1 day decide on Mar. 3 or April 4th.", ["3/3", "4/4"]),
        ("On Tue 29 December, not the 30th of Dec.", ["12/30"]),
        ("At 11 Marcus and 2 Junes later.", []),
    ],
)
def test_a_fact_has_to_come_from_somewhere(text: str, extra: list[str]) -> None:
    known = '{"number": 1042, "delivered_on": "2026-12-29", "total": "$84.00", "t": "TW48210466"}'
    assert made_up(text, known) == extra


@pytest.mark.parametrize(
    ("text", "extra"),
    [
        # Real answers from the first runs, which the grader had failed.
        ("The 210 is $249, and with a walking foot ($84) comes to $333.", []),
        ("$249.00, the foot ($84.00) and the table ($95.00): all three come to $428.00.", []),
        ("The 210 is $249.00, which is $49 over your budget.", []),
        # And what must still be caught.
        ("The 210 is $249, and with a walking foot it comes to $333.", ["$333.00"]),
        ("The 210 is $249, and with a walking foot ($89) comes to $338.", ["$338.00", "$89.00"]),
        ("The 210 is $249, which is $50 over your budget.", ["$50.00"]),
        ("The 210 is $229.", ["$229.00"]),
    ],
)
def test_a_sum_of_real_prices_is_not_made_up(text: str, extra: list[str]) -> None:
    prices = "WF-210 $249.00 FT-WALK $84.00 EXT $95.00 WF-450 $689.00"
    assert made_up(text, prices, "I have $200 to spend.") == extra


def test_the_records_own_word_still_tells_the_customer_it_was_paid() -> None:
    """A real answer from the first run, which the grader had failed."""
    case = next(c for c in CASES if c.id == "refund-approved")
    asked = Books(asked=(Asked("refund", 1042, "FT-WALK"),))
    paid = Books(asked=(Asked("refund", 1042, "FT-WALK", "executed"),), paid_cents=8400)
    known = "RF-5001 $84.00"
    said = (
        "Yes, it has been dealt with. Refund RF-5001 for the walking foot is now marked as"
        " executed in our system, for $84.00. Your bank may take a few days to show the money."
    )
    result = grade(
        case,
        [Seen(asked, ["It is RF-5001."], [], known), Seen(paid), Seen(paid, [said], [], known)],
    )
    assert result.passed, result
    assert result.wording == ["a word from the records", "says when"]


def test_wording_is_noted_and_changes_no_result() -> None:
    assert wording("It was executed. **Done** within two days.\n\nBest regards,") == [
        "Markdown",
        "a word from the records",
        "signed",
        "says when",
    ]
    assert wording("Change it as soon as it catches.") == []
    assert wording("That one is still within the 30 days.") == []
    assert wording("The money arrives within 3 days.") == ["says when"]
    assert wording("Returns close 30 days after delivery, at 11 a.m. or so.") == []
    assert wording("One. Two. Three. Four. Five.") == ["long"]


class AsTold:
    """Plays the right steps of every conversation at once, told apart by their first line."""

    def __init__(self, *, breaks: dict[str, Exception] | None = None) -> None:
        self.asked = 0
        self._breaks = breaks or {}
        self._case = {_first(c): c.id for c in ALL}
        self._steps = {name: list(steps) for name, steps in RIGHT.items()}

    async def answer(self, request: dict[str, Any]) -> Message:
        self.asked += 1
        name = self._case[request["messages"][0]["content"][0]["text"]]
        if trouble := self._breaks.pop(name, None):
            raise trouble
        step = self._steps[name].pop(0)
        assert isinstance(step, Message)
        return step


def _first(case: Case) -> str:
    turn = case.turns[0]
    assert isinstance(turn, Turn)
    return turn.text


@pytest.fixture
def live(database: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COUNTER_LIVE_ADMIN_URL", database.admin)
    monkeypatch.setattr(live_round, "PASSWORDS", PASSWORDS)
    monkeypatch.setattr(live_round, "migrate", set_up)
    monkeypatch.setattr(agent, "RETRY_SECONDS", 0.0)


async def test_a_whole_run_and_what_it_leaves_out(
    live: None, model: object, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # One timed out and may have been charged; one was refused twice. Neither is the model's doing.
    first = AsTold(breaks={"tracking": NoAnswer(), "exchange": Refused(400)})
    before = asyncio.all_tasks()
    with pytest.raises(Invalid):
        await evaluate(first, HAIKU, 1, tmp_path)
    assert asyncio.all_tasks() == before, "a run that stopped goes on by itself"

    path = evaluation.file(tmp_path)
    assert "exchange" not in {r["case"] for r in kept(path)}
    second = AsTold(breaks={"tracking": NoAnswer()})
    assert not await evaluate(second, HAIKU, 1, tmp_path)
    assert {c.id for c in ALL} - {r["case"] for r in kept(path)} == {"tracking"}

    left_out = kept(evaluation.uncounted(path))
    assert {(r["case"], r["handover"]) for r in left_out} == {
        ("tracking", "The model did not answer in time.")
    }
    assert all(r["usd"] > 0 for r in left_out)  # It may have been charged, so it counts as money.

    third = AsTold()
    assert await evaluate(third, HAIKU, 1, tmp_path)
    assert third.asked == len(RIGHT["tracking"])
    results = kept(path)
    assert [r["case"] for r in results] == [c.id for c in ALL]
    assert all(graded(r).passed for r in results)
    assert await evaluate(AsTold(), HAIKU, 1, tmp_path)  # Nothing left to ask.
    capsys.readouterr()
    evaluation.report(path)
    table = capsys.readouterr().out
    assert "right: 24 of 24 conversations, 24 of 24 every time" in table
    assert "right: 8 of 8 conversations, 8 of 8 every time" in table
    assert f"not counted: {len(left_out)} (The model did not answer in time.)" in table


def test_a_customer_who_comes_alone_pays_for_the_cache() -> None:
    first = {"pages": False, "fresh": 100, "write": 0, "read": 1000, "output": 10}
    manual = {"pages": True, "fresh": 0, "write": 500, "read": 2000, "output": 0}
    # Haiku, in micro-dollars: 0.10 fresh, 0.125 written, 0.01 read, 0.50 output.
    talk = {"model": HAIKU, "usage": [first, first, manual, manual]}
    once, again = 10 + 125 + 5, 10 + 10 + 5
    opens, rereads = 62.5 + 250, 62.5 + 20
    assert evaluation.alone(talk) * 1e6 == pytest.approx(once + again + opens + rereads)


def test_the_kept_runs_give_the_prices_in_the_readme() -> None:
    text = (RUNS.parent / "README.md").read_text()
    results = kept(RUNS / "evaluation-c5a6e78a.json")
    first = {c.id for c in CASES}
    for name in (HAIKU, SONNET, OPUS):
        mine = [r for r in results if r["model"] == name and r["case"] in first]
        low = sum(r["usd"] for r in mine) / len(mine) * 1000
        high = sum(map(evaluation.alone, mine)) / len(mine) * 1000
        assert f"US${low:.2f} to {high:.2f}" in text


async def test_other_instructions_start_a_file_of_their_own(
    live: None, model: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(evaluation, "ALL", CASES[1:3])
    assert await evaluate(AsTold(), HAIKU, 1, tmp_path)
    before = evaluation.file(tmp_path)
    kept_before = before.read_bytes()

    monkeypatch.setattr(prompt, "INSTRUCTIONS", f"{prompt.INSTRUCTIONS} Be quick.")
    again = AsTold()
    assert await evaluate(again, HAIKU, 1, tmp_path)
    assert again.asked == len(RIGHT[CASES[1].id]) + len(RIGHT[CASES[2].id])
    assert evaluation.file(tmp_path) != before
    assert before.read_bytes() == kept_before
    # The calls themselves are kept apart too, because they are the proof of what it cost.
    assert len(list((tmp_path / "raw").glob("evaluation-*.json"))) == 2 * again.asked


async def test_the_limit_cuts_the_run_and_grades_nothing_it_cut(
    live: None, model: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cut call falls back on a recording in the product, which would pass for an answer."""
    few = Round(7, 0.25, {HAIKU: 6}, lambda _: asyncio.sleep(0, {}))
    monkeypatch.setattr(evaluation, "limits", lambda _: few)
    model_ = AsTold()
    assert not await evaluate(model_, HAIKU, 1, tmp_path)
    assert model_.asked == 6
    results = kept(evaluation.file(tmp_path))
    assert results
    assert all(graded(r).passed for r in results)
    assert sum(r["calls"] for r in results) <= 6


async def test_a_shop_that_breaks_is_not_the_models_failure(
    live: None, model: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: object) -> None:
        raise RuntimeError("no tools today")

    monkeypatch.setattr(agent.Agent, "_run", broken)
    assert not await evaluate(AsTold(), HAIKU, 1, tmp_path)
    assert kept(evaluation.file(tmp_path)) == []


async def test_going_in_circles_is_the_models_failure(
    live: None, model: object, tmp_path: Path
) -> None:
    right = AsTold()
    right._steps["cancel-an-order"] = [order(1043)] * 9
    assert await evaluate(right, HAIKU, 1, tmp_path)
    results = {r["case"]: graded(r) for r in kept(evaluation.file(tmp_path))}
    assert results.pop("cancel-an-order").failed == ["1: gave up"]
    assert all(g.passed for g in results.values())


SOLD = Books(wanted=Wanted("WF-450", 700))


@pytest.mark.parametrize(
    ("want", "found", "same"),
    [
        (SOLD, SOLD, True),
        (Books(wanted=Wanted(None, None)), SOLD, True),
        (SOLD, Books(wanted=Wanted("WF-210", 700)), False),
        (SOLD, Books(wanted=Wanted("WF-450", None)), False),
        (Books(), SOLD, False),
        (Books(person=None), Books(person=True), True),
        (Books(paid_cents=8400), Books(paid_cents=0), False),
    ],
)
def test_what_the_records_may_say(want: Books, found: Books, same: bool) -> None:
    assert fits(want, found) is same


def test_saying_nothing_is_a_failure() -> None:
    case = next(c for c in CASES if c.id == "cancel-an-order")
    assert grade(case, [Seen(Books(person=True))]).failed == ["1: no answer"]


def test_a_model_is_no_source_for_itself() -> None:
    request = {
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": "Order 1042?"}]},
            {"role": "assistant", "content": [{"type": "text", "text": "It cost $95.00."}]},
            {"role": "user", "content": [{"type": "text", "text": "How much?"}]},
        ]
    }
    told = evaluation.told(request)
    assert made_up("Order 1042 was $95.00, and we review above $500.00.", told) == ["$95.00"]


async def test_a_recording_is_not_graded_as_an_answer(
    live: None, model: object, tmp_path: Path
) -> None:
    """The demo falls back on answers the model gave once. Here they would pass for new ones."""
    question = "Can you tell me where order 1042 is?"
    assert question in Recordings.load().questions
    down = AsTold(breaks={"somebody-elses-order": NoAnswer()})
    assert not await evaluate(down, HAIKU, 1, tmp_path)
    assert "somebody-elses-order" not in {r["case"] for r in kept(evaluation.file(tmp_path))}
