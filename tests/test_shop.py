"""The counter's operations against the seeded shop, one transaction each."""

import asyncio
from datetime import date
from uuid import UUID

import psycopg
import pytest
from conftest import DANA, ELENA, GRACE, MARCUS, PRIYA, TOM, Database
from psycopg import errors

from counterclerk import shop
from counterclerk.db import Pool, ShopClosed, make_pool, on_behalf_of
from counterclerk.identity import Identity

pytestmark = pytest.mark.anyio


def actions(database: Database, shop_id: UUID) -> list[tuple[object, ...]]:
    return database.as_admin(
        "select ref, kind, status from shop.actions where workspace_id = %s order by ref", shop_id
    )


async def test_an_order_says_what_can_come_back(
    database: Database, pool: Pool, shop_id: UUID
) -> None:
    found = await shop.find_order(pool, database.talk(shop_id, DANA), 1042)
    assert found.order is not None
    assert (found.order.status, found.order.tracking) == ("delivered", "TW48210466")
    foot, needles = found.order.items
    assert (foot.total, foot.can_be_returned) == ("$84.00", True)
    assert (needles.total, needles.can_be_returned) == ("$15.00", False)
    assert "final sale" in needles.return_note


async def test_somebody_elses_order_looks_like_no_order(
    database: Database, pool: Pool, shop_id: UUID
) -> None:
    priya = database.talk(shop_id, PRIYA)
    assert await shop.find_order(pool, priya, 1042) == await shop.find_order(pool, priya, 999_999)
    theirs = await shop.request_refund(pool, priya, 1042, "FT-WALK", "wrong size")
    nobodys = await shop.request_refund(pool, priya, 999_999, "FT-WALK", "wrong size")
    assert theirs == nobodys
    assert theirs.code == "not_found"
    assert actions(database, shop_id) == []


async def test_a_refund_waits_and_the_second_ask_finds_the_first(
    database: Database, pool: Pool, shop_id: UUID
) -> None:
    who = database.talk(shop_id, DANA)
    first = await shop.request_refund(pool, who, 1042, "FT-WALK", "does not fit my machine")
    assert first.code == "waiting_for_approval"
    assert first.request is not None
    assert (first.request.reference, first.request.amount) == ("RF-5001", "$84.00")

    again = await shop.request_refund(pool, who, 1042, "FT-WALK", "please refund me")
    assert (again.ok, again.code) == (True, "already_requested")
    other_day = database.talk(shop_id, DANA, "email")
    by_email = await shop.request_refund(pool, other_day, 1042, "FT-WALK", "still waiting")
    assert by_email.request == again.request == first.request

    swap = await shop.request_exchange(pool, other_day, 1042, "FT-WALK", "or swap it")
    assert (swap.ok, swap.code) == (False, "other_request_open")
    assert actions(database, shop_id) == [(5001, "refund", "pending")]
    seen = await shop.find_order(pool, who, 1042)
    assert seen.order is not None
    assert seen.order.items[0].request == first.request
    assert not seen.order.items[0].can_be_returned


async def test_twenty_asks_at_once_make_one_request(
    database: Database, pool: Pool, shop_id: UUID
) -> None:
    talks = [database.talk(shop_id, DANA) for _ in range(10)] * 2
    answers = await asyncio.gather(
        *(
            shop.request_refund(pool, who, 1042, "FT-WALK", "does not fit")
            if n % 2
            else shop.request_exchange(pool, who, 1042, "FT-WALK", "does not fit")
            for n, who in enumerate(talks)
        )
    )
    assert [a.code for a in answers].count("waiting_for_approval") == 1
    assert {a.request.reference for a in answers if a.request} == {"RF-5001"}
    assert len(actions(database, shop_id)) == 1


async def test_a_turned_down_request_is_not_raised_again(
    database: Database, pool: Pool, shop_id: UUID
) -> None:
    who = database.talk(shop_id, DANA)
    await shop.request_refund(pool, who, 1042, "FT-WALK", "does not fit")
    database.decide(
        who,
        "update shop.actions set status = 'rejected', decided_by = 'Rosa', decided_at = now(),"
        " decision_note = 'the box was opened and the screw is missing'",
    )
    again = await shop.request_refund(pool, who, 1042, "FT-WALK", "ask once more")
    assert (again.ok, again.code, again.a_person_can_help) == (False, "rejected_before", True)
    assert "screw is missing" in again.message
    assert len(actions(database, shop_id)) == 1


async def test_an_approved_request_that_failed_goes_to_a_person(
    database: Database, pool: Pool, shop_id: UUID
) -> None:
    who = database.talk(shop_id, DANA)
    await shop.request_refund(pool, who, 1042, "FT-WALK", "does not fit")
    database.decide(who, "update shop.actions set status = 'failed', decided_by = 'Rosa'")
    again = await shop.request_refund(pool, who, 1042, "FT-WALK", "where is my money")
    assert (again.ok, again.code, again.a_person_can_help) == (False, "failed_before", True)
    assert len(actions(database, shop_id)) == 1


@pytest.mark.parametrize(
    ("customer", "order", "sku", "code", "person"),
    [
        (MARCUS, 1017, "PD-Q7", "out_of_window", False),
        (PRIYA, 1039, "WF-450", "over_limit", True),
        (PRIYA, 1031, "BC-WF", "not_delivered", True),
        (TOM, 1040, "BLT-210", "final_sale", False),
        (ELENA, 1036, "WF-90", "cancelled", True),
        (DANA, 1042, "FT-ZIP", "not_found", False),
    ],
)
async def test_the_house_rules_reach_the_queue(
    database: Database,
    pool: Pool,
    shop_id: UUID,
    customer: int,
    order: int,
    sku: str,
    code: str,
    person: bool,
) -> None:
    who = database.talk(shop_id, customer)
    answer = await shop.request_refund(pool, who, order, sku, "does not work")
    assert (answer.ok, answer.code, answer.a_person_can_help) == (False, code, person)
    assert actions(database, shop_id) == []


async def test_day_thirty_still_counts(database: Database, pool: Pool, shop_id: UUID) -> None:
    who = database.talk(shop_id, MARCUS)
    answer = await shop.request_refund(pool, who, 1018, "FT-ROLL", "wrong set")
    assert answer.code == "waiting_for_approval"


async def test_a_refusal_does_not_spend_a_number(
    database: Database, pool: Pool, shop_id: UUID
) -> None:
    await shop.request_refund(pool, database.talk(shop_id, TOM), 1040, "BLT-210", "wrong belt")
    kept = await shop.request_refund(
        pool, database.talk(shop_id, DANA), 1042, "FT-WALK", "does not fit"
    )
    assert kept.request is not None
    assert kept.request.reference == "RF-5001"


async def test_an_exchange_for_the_other_buttonhole_foot(
    database: Database, pool: Pool, shop_id: UUID
) -> None:
    who = database.talk(shop_id, ELENA)
    dear = await shop.request_exchange(pool, who, 1035, "FT-BTNH", "wrong kind", "FT-WALK")
    assert dear.code == "different_price"
    unknown = await shop.request_exchange(pool, who, 1035, "FT-BTNH", "wrong kind", "FT-NOPE")
    assert unknown.code == "unknown_item"
    fine = await shop.request_exchange(pool, who, 1035, "FT-BTNH", "wrong kind", "FT-BTN4")
    assert fine.code == "waiting_for_approval"
    assert database.as_admin(
        "select replacement_sku, amount_cents from shop.actions where workspace_id = %s", shop_id
    ) == [("FT-BTN4", 3600)]


async def test_stock(database: Database, pool: Pool, shop_id: UUID) -> None:
    who = database.talk(shop_id, GRACE)
    found = await shop.check_stock(pool, who, "buttonhole foot")
    assert [(i.sku, i.price, i.in_stock) for i in found.items] == [
        ("FT-BTN4", "$36.00", 3),
        ("FT-BTNH", "$36.00", 5),
    ]
    by_code = await shop.check_stock(pool, who, "wf-450")
    assert "WF-450" in [i.sku for i in by_code.items]
    for query in ("%", "__", "   ", "\\", "serger 9000"):
        assert (await shop.check_stock(pool, who, query)).code == "no_match", query


async def test_booking_the_bench(database: Database, pool: Pool, shop_id: UUID) -> None:
    who = database.talk(shop_id, TOM)
    free = await shop.list_service_slots(pool, who, date(2027, 1, 14))
    first, second = free.slots[:2]
    assert (first.day, first.weekday) == (date(2027, 1, 14), "Thursday")

    booked = await shop.book_service(pool, who, first.slot_id, "Quillon  Q7", "skips stitches")
    assert (booked.code, booked.reference) == ("booked", "WS-3001")
    same = await shop.book_service(pool, who, first.slot_id, "quillon q7", "skips stitches")
    assert (same.ok, same.code, same.reference) == (True, "already_booked", "WS-3001")
    move = await shop.book_service(pool, who, second.slot_id, "Quillon Q7", "skips stitches")
    assert (move.ok, move.code, move.a_person_can_help) == (False, "already_booked", True)
    assert move.slot == booked.slot

    grace = database.talk(shop_id, GRACE)
    late = await shop.book_service(pool, grace, first.slot_id, "Wrenfield 210", "loud")
    assert (late.ok, late.code) == (False, "slot_gone")
    after = await shop.list_service_slots(pool, grace, date(2027, 1, 14))
    assert first not in after.slots
    assert second in after.slots


async def test_the_last_slot_goes_to_one_customer(
    database: Database, pool: Pool, shop_id: UUID
) -> None:
    people = [database.talk(shop_id, c) for c in (DANA, PRIYA, MARCUS, ELENA, TOM, GRACE)]
    slot = (await shop.list_service_slots(pool, people[0])).slots[0]
    answers = await asyncio.gather(
        *(shop.book_service(pool, who, slot.slot_id, "Wrenfield 210", "loud") for who in people)
    )
    assert sorted(a.code for a in answers) == ["booked"] + ["slot_gone"] * 5


async def test_one_machine_two_conversations_one_booking(
    database: Database, pool: Pool, shop_id: UUID
) -> None:
    talks = [database.talk(shop_id, TOM) for _ in range(4)]
    slots = (await shop.list_service_slots(pool, talks[0])).slots
    answers = await asyncio.gather(
        *(
            shop.book_service(pool, who, slot.slot_id, "Quillon Q7", "skips stitches")
            for who, slot in zip(talks, slots, strict=False)
        )
    )
    assert sorted(a.code for a in answers) == ["already_booked"] * 3 + ["booked"]
    assert database.as_admin(
        "select count(*) from shop.service_slots where workspace_id = %s and taken", shop_id
    ) == [(13,)]


async def test_a_sale_is_one_note_per_conversation(
    database: Database, pool: Pool, shop_id: UUID
) -> None:
    who = database.talk(shop_id, GRACE)
    opened = await shop.open_sale(pool, who, "quilts, queen size", 700, None)
    updated = await shop.open_sale(pool, who, "quilts and curtains", None, "WF-450")
    assert (opened.code, updated.code) == ("opened", "updated")
    assert opened.reference == updated.reference == "SL-7001"
    assert (await shop.open_sale(pool, who, "quilts", None, "FT-NOPE")).code == "unknown_item"
    assert database.as_admin(
        "select intended_use, budget_cents, sku from shop.sales where workspace_id = %s", shop_id
    ) == [("quilts and curtains", 70000, "WF-450")]


@pytest.mark.parametrize("state", ["needs_person", "person", "closed"])
async def test_once_a_person_has_it_the_tools_stop_writing(
    database: Database, pool: Pool, shop_id: UUID, state: str
) -> None:
    who = database.talk(shop_id, DANA)
    slot = (await shop.list_service_slots(pool, who)).slots[0]
    database.decide(who, "update shop.conversations set state = %s", state)
    codes = [
        (await shop.request_refund(pool, who, 1042, "FT-WALK", "does not fit")).code,
        (await shop.request_exchange(pool, who, 1042, "FT-WALK", "does not fit")).code,
        (await shop.book_service(pool, who, slot.slot_id, "Wrenfield 210", "loud")).code,
        (await shop.open_sale(pool, who, "quilts", None, None)).code,
        (await shop.hand_to_person(pool, who, "wants a refund for the foot")).code,
    ]
    assert codes == ["with_a_person"] * 5
    assert (await shop.find_order(pool, who, 1042)).ok
    assert actions(database, shop_id) == []


async def test_handing_over_leaves_the_summary(
    database: Database, pool: Pool, shop_id: UUID
) -> None:
    who = database.talk(shop_id, PRIYA)
    answer = await shop.hand_to_person(pool, who, "wants to return the 450, above the limit")
    assert answer.code == "handed_over"
    assert database.as_admin(
        "select state, handoff_summary from shop.conversations where id = %s", who.conversation
    ) == [("needs_person", "wants to return the 450, above the limit")]


async def test_a_person_taking_over_waits_for_a_write_in_flight(
    database: Database, pool: Pool, shop_id: UUID
) -> None:
    who = database.talk(shop_id, DANA)
    take_over = "update shop.conversations set state = 'person'"
    async with on_behalf_of(pool, who) as (conn, _):
        assert await shop.hold_conversation(conn)
        with pytest.raises(errors.LockNotAvailable):
            database.decide(who, "set local lock_timeout = '50ms'; " + take_over)
    assert database.decide(who, take_over) == 1


async def test_a_write_waits_for_a_takeover_in_flight_and_then_gives_up(
    database: Database, pool: Pool, shop_id: UUID
) -> None:
    who = database.talk(shop_id, DANA)
    waiting = "select count(*) from pg_stat_activity where wait_event_type = 'Lock'"
    with psycopg.connect(database.app) as person:
        person.execute("select set_config('app.workspace_id', %s, true)", (str(shop_id),))
        person.execute("update shop.conversations set state = 'person'")
        asking = asyncio.create_task(
            shop.request_refund(pool, who, 1042, "FT-WALK", "does not fit")
        )
        async with asyncio.timeout(5):
            while database.as_admin(waiting) == [(0,)]:  # noqa: ASYNC110 (a lock in Postgres)
                await asyncio.sleep(0.01)
        assert not asking.done()
    assert (await asking).code == "with_a_person"
    assert actions(database, shop_id) == []


async def test_a_connection_goes_back_to_the_pool_belonging_to_nobody(
    database: Database, shop_id: UUID
) -> None:
    who = database.talk(shop_id, DANA)
    async with make_pool(database.tools, size=1) as single:
        assert (await shop.find_order(single, who, 1042)).ok
        async with single.connection() as conn:
            cursor = await conn.execute(
                "select (select count(*) from shop.products) as shelves,"
                " (select count(*) from shop.orders) as orders,"
                " shop.current_customer() as customer, shop.current_conversation() as talk"
            )
            assert await cursor.fetchone() == {
                "shelves": 0,
                "orders": 0,
                "customer": None,
                "talk": None,
            }


async def test_the_bench_does_not_take_a_machine_today(
    database: Database, pool: Pool, shop_id: UUID
) -> None:
    who = database.talk(shop_id, DANA)
    database.as_admin(
        "insert into shop.service_slots (workspace_id, id, day, start_time)"
        " values (%s, 99, '2027-01-12', '16:00')",
        shop_id,
    )
    listed = await shop.list_service_slots(pool, who)
    assert 99 not in [s.slot_id for s in listed.slots]
    assert (await shop.book_service(pool, who, 99, "Wrenfield 210", "loud")).code == "slot_gone"


async def test_a_closed_shop_answers_nothing(database: Database, pool: Pool, shop_id: UUID) -> None:
    who = database.talk(shop_id, DANA)
    database.as_admin(
        "update shop.workspaces set expires_at = now() - interval '1 second' where id = %s", shop_id
    )
    with pytest.raises(ShopClosed):
        await shop.find_order(pool, who, 1042)
    stranger = Identity(UUID(int=7), DANA, who.conversation)
    with pytest.raises(ShopClosed):
        await shop.find_order(pool, stranger, 1042)
