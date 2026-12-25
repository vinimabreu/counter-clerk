"""What holds when the shop is open to anybody: limits by visitor, and answers without the model."""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx2
import pytest
from conftest import DANA, ELENA, GRACE, MARCUS, PRIYA, TOM, Database, Open
from fakes import Scripted, Visitor, says

from counterclerk import api, recorded, worker
from counterclerk.embed import Embedder
from counterclerk.model import NoAnswer, Refused
from counterclerk.recorded import FILE, REFERENCE, Recordings

pytestmark = pytest.mark.anyio

BROKE = {"day_usd": 0}
CUSTOMERS = {
    "Dana Whitlock": DANA,
    "Priya Raman": PRIYA,
    "Marcus Oyelaran": MARCUS,
    "Elena Sorvino": ELENA,
    "Tom Ashby": TOM,
    "Grace": GRACE,
}
CONVERSATIONS: list[list[dict[str, Any]]] = json.loads(
    Path(recorded.__file__).with_name("recordings.json").read_text()
)
REFUND = "The walking foot from order 1042 doesn't fit my machine. Can I get a refund?"


def who(recording: list[dict[str, Any]]) -> int:
    return next(id for name, id in CUSTOMERS.items() if name in recording[1]["content"])


def text(turn: dict[str, Any]) -> str:
    return "".join(b["text"] for b in turn["content"] if b["type"] == "text").strip()


@pytest.mark.parametrize("recording", CONVERSATIONS, ids=lambda r: r[0]["content"][0]["text"][:30])
async def test_every_recording_still_plays_to_its_end(
    shop: Open, database: Database, model: Embedder, recording: list[dict[str, Any]]
) -> None:
    """Against the tools as they are. One that no longer matches has to be recorded again."""
    unused = Scripted()
    async with shop(unused, **BROKE) as visitor:
        talk = await visitor.start(who(recording))
        await visitor.say(talk, text(recording[0]))
        seen = await visitor.read(talk)
    last = seen["messages"][-1]
    assert (last["author"], last["recorded"]) == ("agent", True)
    # This shop is new, so its first request is RF-5001 whatever the number was that day.
    assert last["body"] == REFERENCE.sub("RF-5001", text(recording[-1]))
    asked = [
        b["name"] for t in recording for b in t["content"] if isinstance(b, dict) and "id" in b
    ]
    assert [s["tool"] for s in seen["steps"]] == asked
    assert seen["cost_usd"] == 0
    assert unused.sent == []
    assert database.as_admin("select count(*) from spend.calls") == [(0,)]


async def test_a_recorded_refund_is_a_real_request_with_its_own_reference(
    shop: Open, database: Database
) -> None:
    async with shop(Scripted(), **BROKE) as visitor:
        talk = await visitor.start(DANA)
        database.as_admin(
            "update shop.counters k set value = 5006 from shop.conversations c"
            " where c.id = %s and k.workspace_id = c.workspace_id and k.name = 'action'",
            talk,
        )
        await visitor.say(talk, REFUND)
        assert "reference RF-5007, for $84.00" in (await visitor.lines(talk))[-1][1]
        assert await visitor.post("desk/requests/5007", decision="approve", by="Rosa") == 200
        await visitor.settle()
        seen = await visitor.read(talk)
    assert [r["status"] for r in seen["requests"]] == ["executed"]
    assert [m["recorded"] for m in seen["messages"]] == [False, True, False]


@pytest.mark.parametrize(
    ("customer", "words"),
    [(DANA, REFUND + " Please."), (PRIYA, REFUND)],
    ids=["other words", "another customer"],
)
async def test_what_was_never_recorded_goes_to_a_person(
    shop: Open, customer: int, words: str
) -> None:
    async with shop(Scripted(), **BROKE) as visitor:
        talk = await visitor.start(customer)
        await visitor.say(talk, words)
        assert (await visitor.lines(talk))[-1][0] == "shop"
        [waiting] = await visitor.waiting()
    assert waiting["summary"] == "The assistant's budget is used up."


async def test_a_recording_does_not_go_on_after_the_history_changed(shop: Open) -> None:
    async with shop(Scripted(), **BROKE) as visitor:
        first = await visitor.start(DANA)
        await visitor.say(first, REFUND)
        again = await visitor.start(DANA)
        await visitor.say(again, REFUND)
        assert (await visitor.lines(again))[-1][0] == "shop"


@pytest.mark.parametrize("trouble", [Refused(401), NoAnswer()], ids=["refused", "silent"])
async def test_a_recording_also_covers_an_api_that_does_not_answer(
    shop: Open, trouble: Exception
) -> None:
    question = "Can you tell me where order 1042 is?"
    async with shop(Scripted(trouble, trouble)) as visitor:
        talk = await visitor.start(PRIYA)
        await visitor.say(talk, question)
        last = (await visitor.read(talk))["messages"][-1]
    assert (last["author"], last["recorded"]) == ("agent", True)


async def test_a_live_answer_wins_over_a_recorded_one(shop: Open) -> None:
    async with shop(Scripted(says("Live."))) as visitor:
        talk = await visitor.start(DANA)
        await visitor.say(talk, REFUND)
        last = (await visitor.read(talk))["messages"][-1]
        desk = await visitor.desk()
    assert (last["body"], last["recorded"]) == ("Live.", False)
    assert desk["recorded"] is None


async def test_the_desk_says_when_only_recordings_are_left(shop: Open) -> None:
    for caps in ({"day_usd": 0.0099}, {"month_usd": 0.0099}):
        async with shop(Scripted(), **caps) as visitor:
            assert REFUND in (await visitor.desk())["recorded"]
    async with shop(Scripted(), day_usd=0.01, month_usd=0.01) as visitor:
        assert (await visitor.desk())["recorded"] is None


def test_the_shipped_questions_are_the_first_thing_each_customer_said() -> None:
    questions = Recordings.load().questions
    assert questions == [text(r[0]) for r in CONVERSATIONS]
    assert len(set(questions)) == len(questions)
    # Each of the six has at least one to click on when nothing can be asked live.
    assert {who(r) for r in CONVERSATIONS} == set(CUSTOMERS.values())
    # Signed for the conversation it was written in, so it cannot go into another one.
    assert "thinking" not in FILE.read_text()
    # The panel suggests a question by its exact words, so each has to be one of its suggestions.
    story = (Path(__file__).parents[1] / "web" / "src" / "story.ts").read_text()
    assert [q for q in questions if f'"{q}"' not in story] == []


HEADER = "x-real-ip"


async def live_shops(visitor: Visitor, *addresses: str) -> list[bool]:
    """Open a shop from each address in turn. Whether its assistant answers live."""
    found = []
    for address in addresses:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=visitor.app), base_url="https://shop.example"
        ) as http:
            opened = await http.post("/api/visits", headers={HEADER: address})
            assert opened.status_code == 201
            found.append((await http.get("/api/desk")).json()["recorded"] is None)
    return found


@pytest.fixture
async def limited(shop: Open, database: Database) -> AsyncIterator[Visitor]:
    async with shop(Scripted(), address_header=HEADER) as visitor:
        yield visitor


async def test_without_a_proxy_of_ours_a_header_means_nothing(
    shop: Open, database: Database
) -> None:
    async with shop(Scripted()) as visitor:
        assert await live_shops(visitor, *["203.0.113.9"] * 5) == [True] * 5
    assert database.as_admin("select count(*) from spend.visitors") == [(0,)]


async def test_the_fourth_shop_from_an_address_opens_with_recordings(
    limited: Visitor, database: Database
) -> None:
    here, there = "203.0.113.9", "203.0.113.10"
    assert await live_shops(limited, here, here, here, here, there, here) == [
        *(True, True, True, False, True, False),
    ]
    # The code is kept, never the address, and not for longer than the day.
    kept = database.as_admin("select code, shops from spend.visitors order by shops")
    assert [shops for _, shops in kept] == [1, 1, 5]
    assert all(len(str(code)) == 64 for code, _ in kept)
    database.as_admin("update spend.visitors set day = day - 1")
    assert await live_shops(limited, here) == [True]
    assert database.as_admin("select shops from spend.visitors") == [(1,)]


async def test_an_ipv6_visitor_cannot_walk_through_their_own_addresses(limited: Visitor) -> None:
    assert await live_shops(
        limited, "2001:db8:1:2::1", "2001:db8:1:2::2", "2001:db8:1:2:ffff::3", "2001:db8:1:2::4"
    ) == [True, True, True, False]
    assert await live_shops(limited, "2001:db8:1:3::1") == [True]
    # The same visitor, seen by a server that listens on both.
    assert await live_shops(limited, *["::ffff:198.51.100.7"] * 3, "198.51.100.7") == [
        *(True, True, True, False),
    ]


async def test_a_shop_past_the_limit_never_reaches_the_model(
    shop: Open, database: Database
) -> None:
    model = Scripted()
    async with shop(model) as visitor:
        talk = await visitor.start(DANA)
        database.as_admin(
            "update shop.workspaces w set live = false from shop.conversations c"
            " where c.id = %s and w.id = c.workspace_id",
            talk,
        )
        await visitor.say(talk, "Hi")
        assert (await visitor.waiting())[0]["conversation"] == str(talk)
    assert model.sent == []


async def test_there_is_room_for_so_many_shops(
    shop: Open, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with shop(Scripted()) as visitor:
        [(open_now,)] = database.as_admin("select count(*) - 1 from shop.workspaces")
        assert isinstance(open_now, int)
        monkeypatch.setattr(api, "SHOPS_AT_ONCE", open_now + 1)
        last = await visitor.http.post("/api/visits")
        full = await visitor.http.post("/api/visits")
    assert (last.status_code, full.status_code) == (201, 503)
    assert full.json()["detail"] == "Too many shops are open. Try again later."


async def test_a_visit_cannot_fill_the_disk(shop: Open, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "CONVERSATIONS_PER_VISIT", 2)
    monkeypatch.setattr(api, "ANSWERS_PER_VISIT", 2)
    async with shop(Scripted()) as visitor:
        talk = await visitor.start(DANA)
        await visitor.post(f"desk/conversations/{talk}/take")
        opened = [await visitor.post("conversations", customer_id=DANA) for _ in range(2)]
        path = f"desk/conversations/{talk}/messages"
        said = [await visitor.post(path, name="Rosa", text="Hi") for _ in range(3)]
    assert opened == [201, 429]
    assert said == [200, 200, 429]


async def test_only_so_many_conversations_are_answered_at_once(
    shop: Open, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    database.as_admin("delete from shop.workspaces where id <> shop.template_workspace()")
    monkeypatch.setattr(worker, "AT_ONCE", 2)
    now, most, answered = 0, 0, asyncio.Event()

    async def slow() -> Any:
        nonlocal now, most
        now += 1
        most = max(most, now)
        await answered.wait()
        now -= 1
        return says("Hello.")

    async with shop(Scripted(*[slow] * 5)) as visitor:
        talks: list[UUID] = [await visitor.start(DANA) for _ in range(5)]
        for talk in talks:
            await visitor.post(f"conversations/{talk}/messages", text="Hi")
        while now < 2:  # noqa: ASYNC110
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.2)  # Long enough for a third one, if anything let it through.
        # A sweep that finds the ones in line does not put them there again.
        started = len(visitor.app.state.worker._tasks)
        await visitor.app.state.worker.sweep()
        assert len(visitor.app.state.worker._tasks) == started
        answered.set()
        await visitor.settle()
        last = [(await visitor.lines(talk))[-1] for talk in talks]
    assert most == 2
    assert last == [("agent", "Hello.")] * 5
