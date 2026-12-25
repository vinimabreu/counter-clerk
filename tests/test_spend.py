import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from typing import Any
from uuid import uuid4

import pytest
from anthropic.types import Usage
from conftest import DANA, Database
from fakes import says
from psycopg import errors

from counterclerk import model as model_module
from counterclerk.db import Pool, make_pool
from counterclerk.desk import SandboxPayments
from counterclerk.identity import Identity
from counterclerk.model import Claude, NoAnswer, Refused
from counterclerk.spend import Meter, NoBudget, TooLong, actual, worst_case

pytestmark = pytest.mark.anyio

REQUEST: dict[str, Any] = {"model": "claude-haiku-5-5", "max_tokens": 1000, "messages": []}


def used(fresh: int = 0, write: int = 0, read: int = 0, output: int = 0) -> Usage:
    return Usage(
        input_tokens=fresh,
        cache_creation_input_tokens=write,
        cache_read_input_tokens=read,
        output_tokens=output,
    )


@pytest.fixture
async def app_pool(database: Database) -> AsyncIterator[Pool]:
    database.as_admin("truncate spend.calls")
    async with make_pool(database.app, size=16) as pool:
        yield pool


def who() -> Identity:
    return Identity(uuid4(), DANA, uuid4())


def test_prices() -> None:
    million = used(1_000_000, 1_000_000, 1_000_000, 1_000_000)
    assert actual("claude-haiku-5-5", million) == 735_000
    assert actual("claude-sonnet-5-6", million) == 14_600_000
    assert actual("claude-opus-5-6", million) == 29_200_000
    assert actual("claude-haiku-5-5", used(read=1)) == 1, "a fraction rounds up"


def test_the_worst_case_counts_bytes_and_a_full_answer() -> None:
    size = len(json.dumps(REQUEST))
    assert worst_case(REQUEST) >= (size + 2000) * 0.125 + 500
    accents = REQUEST | {"messages": [{"role": "user", "content": "é" * 100}]}
    plain = REQUEST | {"messages": [{"role": "user", "content": "e" * 100}]}
    assert worst_case(accents) > worst_case(plain)
    with pytest.raises(TooLong):
        worst_case(REQUEST | {"messages": ["x" * 98_000]})
    with pytest.raises(KeyError):
        worst_case(REQUEST | {"model": "a-model-with-no-price"})


async def test_twenty_at_once_cannot_share_the_last_cent(
    app_pool: Pool, database: Database
) -> None:
    bound = worst_case(REQUEST)
    meter = Meter(app_pool, day_usd=(bound * 5 + 1) / 1e6, month_usd=1)

    async def reserve() -> bool:
        try:
            await meter.reserve(who(), REQUEST)
        except NoBudget:
            return False
        return True

    assert sum(await asyncio.gather(*(reserve() for _ in range(20)))) == 5
    assert database.as_admin("select sum(reserved_micros) from spend.calls") == [(bound * 5,)]


async def test_a_reservation_waits_for_the_one_before_it(app_pool: Pool) -> None:
    ids = "gen_random_uuid(), gen_random_uuid(), gen_random_uuid()"
    reserve = f"select spend.reserve({ids}, 'a-model', 1, 9, 9)"
    async with app_pool.connection() as first, app_pool.connection() as second:
        await first.execute(reserve)
        await second.execute("set local lock_timeout = '100ms'")
        with pytest.raises(errors.LockNotAvailable):
            await second.execute(reserve)
        await second.rollback()


async def test_what_was_not_spent_comes_back_and_silence_does_not(app_pool: Pool) -> None:
    meter = Meter(app_pool, day_usd=worst_case(REQUEST) * 1.5 / 1e6, month_usd=1)
    await meter.settle(await meter.reserve(who(), REQUEST), REQUEST, used(100, output=10))
    await meter.void(await meter.reserve(who(), REQUEST))
    await meter.reserve(who(), REQUEST)
    with pytest.raises(NoBudget):
        await meter.reserve(who(), REQUEST)


async def test_a_day_and_a_month_are_counted_apart(app_pool: Pool, database: Database) -> None:
    bound = worst_case(REQUEST)
    meter = Meter(app_pool, day_usd=bound * 1.5 / 1e6, month_usd=bound * 2.5 / 1e6)
    old = "update spend.calls set created_at = now() - interval '{}'"
    await meter.reserve(who(), REQUEST)
    database.as_admin(old.format("40 days"))
    await meter.reserve(who(), REQUEST)
    with pytest.raises(NoBudget):
        await meter.reserve(who(), REQUEST)
    month_only = Meter(app_pool, day_usd=1, month_usd=bound * 1.5 / 1e6)
    with pytest.raises(NoBudget):
        await month_only.reserve(who(), REQUEST)


async def test_a_call_above_its_bound_stops_everything(app_pool: Pool) -> None:
    meter = Meter(app_pool, day_usd=1, month_usd=1)
    assert await meter.has_room(uuid4())
    await meter.settle(await meter.reserve(who(), REQUEST), REQUEST, used(output=1_000))
    assert await meter.has_room(uuid4())
    # Little enough to fit under the caps many times over, so only the alarm can stop the next one.
    await meter.settle(await meter.reserve(who(), REQUEST), REQUEST, used(output=20_000))
    assert not await meter.has_room(uuid4())
    with pytest.raises(NoBudget):
        await meter.reserve(who(), REQUEST)


async def test_a_call_is_settled_once(app_pool: Pool) -> None:
    meter = Meter(app_pool, day_usd=1, month_usd=1)
    call = await meter.reserve(who(), REQUEST)
    await meter.void(call)
    with pytest.raises(Exception, match="no open call"):
        await meter.settle(call, REQUEST, used(1))


async def test_the_payment_sandbox_pays_once_per_key(app_pool: Pool, database: Database) -> None:
    shop, sandbox = database.new_shop(), SandboxPayments(app_pool)
    await asyncio.gather(*(sandbox.refund(shop, "RF-5001", 8400) for _ in range(5)))
    assert database.as_admin(
        "select request_key, amount_cents from shop.payments where workspace_id = %s", shop
    ) == [("RF-5001", 8400)]


async def test_deleting_a_shop_does_not_give_the_money_back(
    app_pool: Pool, database: Database
) -> None:
    shop = database.new_shop()
    talk = database.talk(shop, DANA)
    await Meter(app_pool, day_usd=1, month_usd=1).reserve(talk, REQUEST)
    database.as_admin("update shop.workspaces set expires_at = now() where id = %s", shop)
    async with app_pool.connection() as conn:
        await conn.execute("select shop.purge_expired_workspaces()")
    assert database.as_admin("select 1 from shop.workspaces where id = %s", shop) == []
    assert database.as_admin("select count(*) from spend.calls") == [(1,)]


@pytest.fixture
def fake_api() -> Iterator[tuple[str, list[Any]]]:
    """Answers with whatever status is next in the list. None never answers."""
    plan: list[Any] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["content-length"]))
            step = plan.pop(0)
            if step is None:
                self.close_connection = True
                self.connection.close()
                return
            body = says("Hello.").to_json() if step == 200 else '{"type":"error"}'
            self.send_response(step)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body.encode())))
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *_: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", plan
    server.shutdown()


async def test_the_client_makes_one_request_and_says_what_happened(
    fake_api: tuple[str, list[Any]],
) -> None:
    url, plan = fake_api
    claude = Claude("not-a-key", url)
    plan += [200, 529, 400, None, "never reached"]
    assert (await claude.answer(REQUEST)).stop_reason == "end_turn"
    with pytest.raises(Refused) as overloaded:
        await claude.answer(REQUEST)
    assert overloaded.value.worth_retrying
    with pytest.raises(Refused) as bad:
        await claude.answer(REQUEST)
    assert not bad.value.worth_retrying
    with pytest.raises(NoAnswer):
        await claude.answer(REQUEST)
    assert plan == ["never reached"], "each answer was one request, with no retry of its own"


async def test_no_test_can_reach_the_real_api() -> None:
    with pytest.raises(NoAnswer) as stopped:
        await Claude("not-a-key").answer(REQUEST)
    cause: BaseException | None = stopped.value
    while cause and "tests do not leave this machine" not in str(cause):
        cause = cause.__cause__ or cause.__context__
    assert cause is not None


async def test_a_slow_answer_is_cut_and_a_missing_key_does_not_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(model_module, "SECONDS", 0.05)

    class Slow:
        class messages:  # noqa: N801
            @staticmethod
            async def create(**_: object) -> None:
                await asyncio.sleep(5)

    claude = Claude("not-a-key")
    monkeypatch.setattr(claude, "_client", Slow)
    with pytest.raises(NoAnswer):
        await claude.answer(REQUEST)
    with pytest.raises(ValueError, match="nothing is picked up"):
        Claude("")
