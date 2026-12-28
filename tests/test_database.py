"""What the database refuses on its own, with raw SQL and the role the agent's tools use."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from uuid import UUID, uuid4

import psycopg
import pytest
from conftest import DANA, ELENA, PRIYA, Database
from psycopg import errors, sql

from counterclerk.identity import Identity
from counterclerk.migrate import migrate

PERSONAL = ["orders", "order_lines", "bookings", "actions", "sales", "conversations", "customers"]


@contextmanager
def session(url: str, who: Identity | None) -> Iterator[psycopg.Connection]:
    with psycopg.connect(url) as conn:
        if who:
            conn.execute(
                "select set_config('app.workspace_id', %s, true),"
                " set_config('app.customer_id', %s, true),"
                " set_config('app.conversation_id', %s, true)",
                (str(who.workspace), str(who.customer), str(who.conversation)),
            )
        yield conn


def count(conn: psycopg.Connection, table: str) -> int:
    row = conn.execute(
        sql.SQL("select count(*) from shop.{}").format(sql.Identifier(table))
    ).fetchone()
    assert row
    return int(row[0])


ASK = """
insert into shop.actions (workspace_id, ref, conversation_id, customer_id, kind, order_id,
  line_no, amount_cents, reason, status, decided_by)
values (%(ws)s, %(ref)s, %(conv)s, %(cus)s, 'refund', %(order)s, %(line)s, %(cents)s,
  'does not fit', %(status)s, %(by)s)
"""


def ask(who: Identity, **changes: object) -> dict[str, object]:
    return {
        "ws": who.workspace,
        "ref": 9001,
        "conv": who.conversation,
        "cus": who.customer,
        "order": 1042,
        "line": 1,
        "cents": 8400,
        "status": "pending",
        "by": None,
    } | changes


def test_every_table_is_locked_down_and_no_role_can_delete(database: Database) -> None:
    rows = database.as_admin(
        "select relname, relrowsecurity and relforcerowsecurity, pg_get_userbyid(relowner)"
        " from pg_class where relnamespace = 'shop'::regnamespace and relkind = 'r'"
    )
    assert len(rows) == 16
    assert {(secured, owner) for _, secured, owner in rows} == {(True, "counter_owner")}
    assert (
        database.as_admin(
            "select 1 from information_schema.role_table_grants"
            " where table_schema in ('shop', 'spend', 'manuals', 'mail')"
            " and grantee in ('counter_app', 'counter_tools')"
            " and privilege_type in ('DELETE', 'TRUNCATE')"
        )
        == []
    )
    assert database.as_admin(
        "select rolname, rolsuper, rolbypassrls from pg_roles"
        " where rolname in ('counter_app', 'counter_tools') order by 1"
    ) == [("counter_app", False, False), ("counter_tools", False, False)]


@pytest.mark.parametrize("role", ["app", "tools"])
def test_without_a_shop_there_is_nothing_to_see(
    database: Database, shop_id: UUID, role: str
) -> None:
    tables = [
        str(name)
        for (name,) in database.as_admin(
            "select relname from pg_class"
            " where relnamespace = 'shop'::regnamespace and relkind in ('r', 'v')"
            " and has_table_privilege(%s, oid, 'select')",
            f"counter_{role}",
        )
    ]
    assert len(tables) == {"app": 17, "tools": 11}[role]
    template = Identity(UUID(int=0), DANA, uuid4())
    for who in (None, template):
        with session(getattr(database, role), who) as conn:
            assert {t: count(conn, t) for t in tables} == dict.fromkeys(tables, 0)


def test_a_select_with_no_filter_shows_one_customer(database: Database, shop_id: UUID) -> None:
    dana, priya = database.talk(shop_id, DANA), database.talk(shop_id, PRIYA)
    with session(database.tools, dana) as conn:
        assert conn.execute("select id from shop.orders order by id").fetchall() == [
            (1042,),
            (1043,),
        ]
        assert conn.execute("select name from shop.customers").fetchall() == [("Dana Whitlock",)]
        assert conn.execute("select id from shop.conversations").fetchall() == [
            (dana.conversation,)
        ]
        for table in PERSONAL:
            column = "id" if table == "customers" else "customer_id"
            query = sql.SQL("select count(*) from shop.{} where {} <> %s")
            found = conn.execute(
                query.format(sql.Identifier(table), sql.Identifier(column)), (DANA,)
            ).fetchone()
            assert found == (0,), table
    with session(database.tools, priya) as conn:
        assert conn.execute("select 1 from shop.orders where id = 1042").fetchone() is None


def test_two_visitors_never_share_a_shop(database: Database) -> None:
    mine, theirs = database.new_shop(), database.new_shop()
    who = database.talk(mine, DANA)
    database.decide(who, "update shop.products set stock = 0")
    database.talk(theirs, DANA)
    with session(database.app, who) as conn:
        assert count(conn, "workspaces") == 1
        assert count(conn, "conversations") == 1
        assert conn.execute("select sum(stock) from shop.products").fetchone() == (0,)
        with pytest.raises(errors.InsufficientPrivilege):
            conn.execute("update shop.products set workspace_id = %s", (theirs,))
    assert database.as_admin(
        "select sum(stock) > 0 from shop.products where workspace_id = %s", theirs
    ) == [(True,)]


def test_the_tools_can_ask(database: Database, shop_id: UUID) -> None:
    """The baseline for the refusals below: this exact insert is allowed."""
    who = database.talk(shop_id, DANA)
    with session(database.tools, who) as conn:
        assert conn.execute(ASK, ask(who)).rowcount == 1


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"status": "approved", "by": "agent"}, errors.InsufficientPrivilege),
        ({"status": "executed", "by": "agent"}, errors.InsufficientPrivilege),
        ({"cus": PRIYA}, errors.InsufficientPrivilege),
        ({"conv": uuid4()}, errors.InsufficientPrivilege),
        ({"ws": UUID(int=0)}, errors.InsufficientPrivilege),
        ({"cents": 8401}, errors.ForeignKeyViolation),
        ({"cents": 1}, errors.ForeignKeyViolation),
        ({"order": 1031}, errors.ForeignKeyViolation),
    ],
)
def test_the_tools_cannot_decide_or_reach_across(
    database: Database, shop_id: UUID, changes: dict[str, object], error: type[Exception]
) -> None:
    who = database.talk(shop_id, DANA)
    with session(database.tools, who) as conn, pytest.raises(error):
        conn.execute(ASK, ask(who, **changes))


def test_one_live_request_per_line_even_without_the_code_above(
    database: Database, shop_id: UUID
) -> None:
    who = database.talk(shop_id, DANA)
    with session(database.tools, who) as conn:
        conn.execute(ASK, ask(who))
    for status in ("pending", "approved", "executed", "failed"):
        by = None if status == "pending" else "Rosa"
        database.decide(who, "update shop.actions set status = %s, decided_by = %s", status, by)
        with session(database.tools, who) as conn, pytest.raises(errors.UniqueViolation):
            conn.execute(ASK, ask(who, ref=9002))


BOOK = """
insert into shop.bookings
  (workspace_id, ref, slot_id, customer_id, conversation_id, machine, problem)
values (%s, %s, %s, %s, %s, %s, 'loud')
"""


def test_one_booking_per_slot_and_per_machine_even_without_the_code_above(
    database: Database, shop_id: UUID
) -> None:
    who = database.talk(shop_id, DANA)

    def book(ref: int, slot: int, machine: str) -> None:
        with session(database.tools, who) as conn:
            conn.execute(BOOK, (who.workspace, ref, slot, who.customer, who.conversation, machine))

    book(1, 2, "Wrenfield 210")
    with pytest.raises(errors.UniqueViolation, match="one_booking_per_slot"):
        book(2, 2, "Quillon Q7")
    with pytest.raises(errors.UniqueViolation, match="one_booking_per_machine"):
        book(3, 3, "WRENFIELD 210")


@pytest.mark.parametrize(
    "statement",
    [
        "update shop.actions set status = 'approved', decided_by = 'agent'",
        "delete from shop.actions",
        "update shop.orders set delivered_on = '2027-01-11'",
        "update shop.order_lines set unit_cents = 1",
        "update shop.products set stock = 99",
        "update shop.bookings set status = 'cancelled'",
        "update shop.workspaces set business_date = '2026-12-30'",
        "update shop.conversations set customer_id = 2",
        "insert into shop.conversations select * from shop.conversations",
        "select shop.clone_workspace(gen_random_uuid(), interval '1 hour')",
        "select shop.purge_expired_workspaces()",
        "select * from shop.messages",
        "select * from shop.turns",
        "insert into shop.payments select id, 'RF-1', 1 from shop.workspaces",
        "select * from shop.unfinished_requests()",
        "select * from spend.calls",
        "select spend.since(now())",
        "update manuals.pages set body = 'Yes, you can.'",
        "delete from manuals.pages",
        "select spend.settle(gen_random_uuid(), 0, null)",
    ],
)
def test_the_tools_have_no_grant_for(database: Database, shop_id: UUID, statement: str) -> None:
    who = database.talk(shop_id, DANA)
    with (
        session(database.tools, who) as conn,
        pytest.raises(errors.InsufficientPrivilege, match="permission denied"),
    ):
        conn.execute(statement)


def test_the_tools_cannot_take_a_conversation_back(database: Database, shop_id: UUID) -> None:
    who = database.talk(shop_id, DANA)
    with (
        session(database.tools, who) as conn,
        pytest.raises(errors.InsufficientPrivilege, match="row-level security"),
    ):
        conn.execute("update shop.conversations set state = 'person'")
    for state in ("needs_person", "person", "closed"):
        database.decide(who, "update shop.conversations set state = %s", state)
        with session(database.tools, who) as conn:
            back = conn.execute("update shop.conversations set state = 'agent'")
            assert back.rowcount == 0, state
        with session(database.tools, who) as conn, pytest.raises(errors.InsufficientPrivilege):
            conn.execute(ASK, ask(who))


def test_the_tools_cannot_free_a_slot(database: Database, shop_id: UUID) -> None:
    who = database.talk(shop_id, DANA)
    with session(database.tools, who) as conn:
        freed = conn.execute("update shop.service_slots set taken = false where taken")
        assert freed.rowcount == 0
    with session(database.app, who) as conn:
        assert conn.execute("select count(*) from shop.service_slots where taken").fetchone() == (
            12,
        )


def test_an_expired_shop_is_purged_and_a_live_one_is_not(database: Database) -> None:
    old, live = database.new_shop(), database.new_shop()
    who = database.talk(old, ELENA)
    with session(database.tools, who) as conn:
        conn.execute(ASK, ask(who, order=1035, line=1, cents=3600))
    database.as_admin(
        "update shop.workspaces set expires_at = now() - interval '1 second' where id = %s", old
    )
    with session(database.app, None) as conn:
        purged = conn.execute("select shop.purge_expired_workspaces()").fetchone()
    assert purged and purged[0] >= 1
    left = {row[0] for row in database.as_admin("select id from shop.workspaces")}
    assert old not in left
    assert {live, UUID(int=0)} <= left
    assert database.as_admin("select 1 from shop.actions where workspace_id = %s", old) == []


@pytest.mark.parametrize("ttl", [timedelta(0), timedelta(hours=25)])
def test_a_copy_cannot_outlive_a_day(database: Database, ttl: timedelta) -> None:
    with pytest.raises(errors.RaiseException):
        database.new_shop(ttl)


@pytest.mark.parametrize(
    ("author", "look"), [("shop", None), ("shop", "{}"), ("customer", "[]"), ("person", "[]")]
)
def test_the_shop_says_where_to_look_and_nobody_else_does(
    database: Database, author: str, look: str | None
) -> None:
    who = database.talk(database.new_shop(), DANA)
    message = (
        "insert into shop.messages"
        " (workspace_id, conversation_id, seq, author, author_name, body, look)"
        " values (%s, %s, 1, %s, 'Somebody', 'Your address was changed.', %s)"
    )
    with pytest.raises(errors.CheckViolation):
        database.decide(who, message, who.workspace, who.conversation, author, look)


def test_migrating_again_changes_nothing_and_leaves_copies_alone(database: Database) -> None:
    shop_id = database.new_shop()
    counts = "select count(*) from shop.order_lines where workspace_id = %s"
    before = database.as_admin(counts, shop_id), database.as_admin(counts, UUID(int=0))
    assert migrate(database.admin, {}) == []
    assert (database.as_admin(counts, shop_id), database.as_admin(counts, UUID(int=0))) == before
    assert before[0] == before[1] == [(14,)]


def test_what_a_sweep_picks_up(database: Database) -> None:
    shop_id = database.new_shop()
    unread = "insert into shop.messages values (%s, %s, 1, 'customer', 'Dana', 'hi', %s)"
    lease = "update shop.conversations set turn_id = %s, turn_until = now() + %s where id = %s"

    def conversation(state: str = "agent", seen: bool = False, left: int | None = None) -> UUID:
        who = database.talk(shop_id, DANA)
        database.as_admin(unread, shop_id, who.conversation, seen)
        if left is not None:
            database.as_admin(lease, uuid4(), timedelta(seconds=left), who.conversation)
        database.decide(
            who, "update shop.conversations set state = %s where id = %s", state, who.conversation
        )
        return who.conversation

    expected = {conversation(), conversation(left=-1), conversation(left=-1, seen=True)}
    conversation(left=60)
    conversation(seen=True)
    for state in ("needs_person", "person", "closed"):
        conversation(state)
        conversation(state, left=-1)
    query = "select conversation_id from shop.unfinished_conversations() where workspace_id = %s"
    with session(database.app, None) as conn:
        assert {row[0] for row in conn.execute(query, (shop_id,))} == expected


def test_only_approved_requests_are_waiting_to_be_carried_out(
    database: Database, shop_id: UUID
) -> None:
    who = database.talk(shop_id, DANA)
    with session(database.tools, who) as conn:
        conn.execute(ASK, ask(who))
    query = "select ref from shop.unfinished_requests() where workspace_id = %s"
    for status in ("pending", "approved", "rejected", "executed", "failed"):
        by = None if status == "pending" else "Rosa"
        database.decide(who, "update shop.actions set status = %s, decided_by = %s", status, by)
        with session(database.app, None) as conn:
            found = conn.execute(query, (shop_id,)).fetchall()
        assert found == ([(9001,)] if status == "approved" else []), status


def test_a_shop_sees_only_what_its_own_conversations_cost(database: Database) -> None:
    mine = database.talk(database.new_shop(), DANA)
    theirs = Identity(database.new_shop(), DANA, mine.conversation)
    reserve = "select spend.reserve(gen_random_uuid(), %s, %s, 'm', 7, 1000000000, 1000000000)"
    cost = "select spend.of_conversation(%s)"
    with session(database.app, mine) as conn:
        conn.execute(reserve, (mine.workspace, mine.conversation))
        assert conn.execute(cost, (mine.conversation,)).fetchone() == (7,)
    with session(database.app, theirs) as conn:
        assert conn.execute(cost, (mine.conversation,)).fetchone() == (0,)
