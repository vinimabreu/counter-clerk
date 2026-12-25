"""What the shop files in HubSpot, and what happens when HubSpot does not take it."""

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any
from uuid import UUID

import httpx2
import psycopg
import pytest
from conftest import DANA, PRIYA, TOM, Database, Open
from fakes import Scripted, Visitor, calls, says
from others import CRM_KEY, NEW_DEAL_LACKS, HubSpot, invalid, trouble
from psycopg import sql

from counterclerk.crm import Crm
from counterclerk.hubspot import KEY
from counterclerk.rounds import Unreachable

pytestmark = pytest.mark.anyio

QUILTS = ("open_sale", {"intended_use": "quilts, queen size", "budget_usd": 700})
CURTAINS = ("open_sale", {"intended_use": "quilts and curtains", "sku": "WF-450"})


class Desk(Visitor):
    hubspot: HubSpot

    async def round(self) -> None:
        records: Crm = self.app.state.records
        await records.deliver()

    async def sells(self, customer: int = DANA) -> UUID:
        talk = await self.start(customer)
        await self.say(talk, "I want a machine for quilts.")
        return talk

    async def crm(self, talk: UUID) -> list[tuple[Any, ...]]:
        return [tuple(r.values()) for r in (await self.read(talk))["crm"]]

    @property
    def deal(self) -> dict[str, str]:
        [deal] = self.hubspot.deals.values()
        return deal


type OpenDesk = Callable[..., AbstractAsyncContextManager[Desk]]

SENT = [("contact", None, "sent", None), ("deal", "SL-7001", "sent", None)]
WAITING = [("contact", None, "waiting", None), ("deal", "SL-7001", "waiting", None)]


@pytest.fixture
def filing(database: Database, shop: Open) -> OpenDesk:
    @asynccontextmanager
    async def open_it(*steps: Any, hubspot: HubSpot | None = None) -> AsyncIterator[Desk]:
        # The queue serves every shop there is, so what other tests left must not be waiting.
        database.as_admin("delete from shop.conversations")
        account = hubspot or HubSpot()
        transport = httpx2.MockTransport(account)
        async with shop(Scripted(*steps), transport=transport, hubspot_key=CRM_KEY) as visitor:
            visitor.__class__ = Desk
            assert isinstance(visitor, Desk)
            visitor.hubspot = account
            yield visitor

    return open_it


def _shop(database: Database) -> UUID:
    [(shop,)] = database.as_admin("select workspace_id from shop.sales")
    return UUID(str(shop))


def a_sale(*more: Any) -> list[Any]:
    return [calls(QUILTS), says("The sales team will call you."), *more]


async def test_a_sale_becomes_a_contact_with_a_deal(filing: OpenDesk) -> None:
    async with filing(*a_sale()) as desk:
        talk = await desk.sells()
        assert await desk.crm(talk) == WAITING
        await desk.round()
        await desk.round()
        assert await desk.crm(talk) == SENT
        [(contact, dana)] = desk.hubspot.contacts.items()
        assert dana == {
            "email": "dana@whitlock.example.com",
            "firstname": "Dana",
            "lastname": "Whitlock",
            "city": "Asheville",
        }
        reference = desk.deal.pop(KEY)
        assert reference.endswith("-sl-7001")
        assert desk.deal == {
            "dealname": "Dana Whitlock, SL-7001",
            "description": "Wants it for: quilts, queen size\nBudget: $700.00",
            "amount": "700.00",
            # The first ones that are in use, in the order the account shows them.
            "pipeline": "default",
            "dealstage": "asked",
        }
        assert desk.hubspot.links == {(*desk.hubspot.deals, contact)}


async def test_a_single_name_is_a_first_name(filing: OpenDesk, database: Database) -> None:
    async with filing(says("Hello.")) as desk:
        database.as_admin(
            "update shop.customers set name = 'Dana', city = ''"
            " where id = %s and workspace_id <> shop.template_workspace()",
            DANA,
        )
        await desk.say(await desk.start(DANA), "Hello")
        await desk.round()
        [dana] = desk.hubspot.contacts.values()
        assert dana == {"email": "dana@whitlock.example.com", "firstname": "Dana"}


async def test_what_is_there_is_not_sent_again(filing: OpenDesk) -> None:
    async with filing(*a_sale()) as desk:
        await desk.sells()
        await desk.round()
        await desk.round()
        before = len(desk.hubspot.asked)
        await desk.round()
        assert len(desk.hubspot.asked) == before


async def test_only_who_wrote_is_filed(filing: OpenDesk) -> None:
    async with filing(says("Hello.")) as desk:
        await desk.start(TOM)
        await desk.round()
        assert desk.hubspot.asked == []
        talk = await desk.start(PRIYA)
        await desk.say(talk, "Hello")
        await desk.round()
        assert [c["firstname"] for c in desk.hubspot.contacts.values()] == ["Priya"]
        assert await desk.crm(talk) == SENT[:1]
        # Somebody at the shop wrote first, and Tom never did.
        quiet = await desk.start(TOM)
        assert await desk.post(f"desk/conversations/{quiet}/take") == 200
        said = {"name": "Ines", "text": "Hello Tom"}
        assert await desk.post(f"desk/conversations/{quiet}/messages", **said) == 200
        await desk.round()
        assert await desk.crm(quiet) == []


async def test_a_sale_that_changes_is_the_same_deal(filing: OpenDesk) -> None:
    async with filing(*a_sale(calls(CURTAINS), says("Noted."))) as desk:
        talk = await desk.sells()
        await desk.round()
        await desk.round()
        # What the sales team did to it in the meantime.
        desk.deal.update(dealstage="decided", dealname="Dana, the big one", amount="650.00")
        await desk.say(talk, "Curtains too. The 450, maybe.")
        assert await desk.crm(talk) == [SENT[0], WAITING[1]]
        await desk.round()
        assert await desk.crm(talk) == SENT
        assert desk.hubspot.wrote[-1].keys() == {"description"}
        assert "quilts and curtains\nAsked about: Wrenfield 450" in desk.deal["description"]
        assert desk.deal["dealstage"] == "decided"
        assert desk.deal["dealname"] == "Dana, the big one"
        assert desk.deal["amount"] == "650.00"


async def test_a_deal_the_sales_team_deleted_stays_deleted(filing: OpenDesk) -> None:
    async with filing(*a_sale(calls(CURTAINS), says("Noted."))) as desk:
        talk = await desk.sells()
        await desk.round()
        await desk.round()
        assert await desk.crm(talk) == SENT
        desk.hubspot.deals.clear()
        await desk.say(talk, "Curtains too.")
        await desk.round()
        why = f"400, {NEW_DEAL_LACKS}: [dealname, pipeline, dealstage]"
        assert await desk.crm(talk) == [SENT[0], ("deal", "SL-7001", "refused", why)]
        assert not desk.hubspot.deals


@pytest.mark.parametrize("customer", range(1, 7))
async def test_everybody_in_the_shop_has_an_address_hubspot_takes(
    filing: OpenDesk, customer: int
) -> None:
    async with filing(says("Hello.")) as desk:
        talk = await desk.start(customer)
        await desk.say(talk, "Hello")
        await desk.round()
        assert await desk.crm(talk) == SENT[:1]


@pytest.mark.parametrize("lost", ["contacts/batch", "properties", "0-3/batch", "associations"])
async def test_a_lost_answer_makes_no_second_copy(filing: OpenDesk, lost: str) -> None:
    async with filing(*a_sale()) as desk:
        talk = await desk.sells()
        desk.hubspot.loses_the_answer_to = lost
        for _ in range(2):
            try:
                await desk.round()
            except Unreachable:
                assert await desk.crm(talk) != SENT
        await desk.round()
        assert await desk.crm(talk) == SENT
        assert desk.hubspot.loses_the_answer_to is None
        assert len(desk.hubspot.contacts) == len(desk.hubspot.deals) == 1
        assert len(desk.hubspot.links) == 1


async def test_a_change_while_it_is_being_sent_goes_too(
    filing: OpenDesk, database: Database
) -> None:
    async with filing(*a_sale()) as desk:
        talk = await desk.sells()
        await desk.round()

        def cheaper() -> None:
            database.as_admin("update shop.sales set budget_cents = 50000")

        desk.hubspot.meanwhile = cheaper
        await desk.round()
        assert desk.deal["amount"] == "700.00"
        assert await desk.crm(talk) == [SENT[0], WAITING[1]]
        await desk.round()
        assert desk.deal["amount"] == "500.00"
        assert await desk.crm(talk) == SENT


async def test_a_refused_record_says_why_and_keeps_nobody_waiting(
    filing: OpenDesk, database: Database
) -> None:
    async with filing(*a_sale(says("Hello."))) as desk:
        desk.hubspot.turns_down["dana@whitlock.example.com"] = "Email address is invalid"
        talk = await desk.sells()
        other = await desk.start(PRIYA)
        await desk.say(other, "Hello")
        await desk.round()
        why = "400, Email address is invalid"
        held = ("deal", "SL-7001", "waiting", "needs the contact")
        assert await desk.crm(talk) == [("contact", None, "refused", why), held]
        assert await desk.crm(other) == SENT[:1]
        # Asking again at once would hear the same. A day later, somebody may have fixed it.
        desk.hubspot.turns_down.clear()
        await desk.round()
        assert len(desk.hubspot.contacts) == 1
        database.as_admin("update shop.crm_records set again_at = now() where kind = 'contact'")
        await desk.round()
        await desk.round()
        assert await desk.crm(talk) == SENT


async def test_what_was_refused_once_can_come_back(filing: OpenDesk, database: Database) -> None:
    async with filing(*a_sale()) as desk:
        talk = await desk.sells()
        await desk.round()
        desk.hubspot.turns_down[f"{_shop(database).hex}-sl-7001"] = "Not today"
        await desk.round()
        desk.hubspot.turns_down.clear()
        database.as_admin("update shop.crm_records set again_at = now() where kind = 'deal'")
        for cents in (70000, 50000, 70000):
            database.as_admin("update shop.sales set budget_cents = %s", cents)
            await desk.round()
            assert await desk.crm(talk) == SENT
            assert desk.deal["amount"] == f"{cents / 100:.2f}"


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        (invalid("No such stage"), "400, No such stage"),
        (trouble(400, "One or more associations are invalid"), "400, One or more"),
        (httpx2.Response(207, json={"results": [], "errors": [{"message": "Too long"}]}), "Too"),
        (httpx2.Response(400, json={"errors": []}), "400, no reason given"),
    ],
)
async def test_a_refused_record_is_tried_again_once_it_changes(
    filing: OpenDesk, answer: httpx2.Response, problem: str
) -> None:
    async with filing(*a_sale(calls(CURTAINS), says("Noted."))) as desk:
        talk = await desk.sells()
        await desk.round()
        desk.hubspot.trouble = [trouble(404), httpx2.Response(201, json={})]
        desk.hubspot.trouble += [httpx2.Response(200, json={"results": desk.hubspot.pipelines})]
        desk.hubspot.trouble += [answer]
        await desk.round()
        contact, (*deal, why) = await desk.crm(talk)
        assert (contact, deal) == (SENT[0], ["deal", "SL-7001", "refused"])
        assert why.startswith(problem)
        assert "{" not in why
        await desk.say(talk, "Curtains too.")
        assert await desk.crm(talk) == [SENT[0], WAITING[1]]
        desk.hubspot.properties[KEY] = {"hasUniqueValue": True}
        await desk.round()
        assert await desk.crm(talk) == SENT


@pytest.mark.parametrize("status", [408, 423, 477, 500])
async def test_a_record_that_has_to_wait_waits_alone(
    filing: OpenDesk, database: Database, status: int
) -> None:
    async with filing(says("Hello."), says("Hello.")) as desk:
        talks = [await desk.start(customer) for customer in (DANA, PRIYA)]
        for talk in talks:
            await desk.say(talk, "Hello")
        desk.hubspot.trouble = [trouble(status, "locked")]
        await desk.round()
        slow = ("contact", None, "waiting", f"HubSpot: {status}, locked")
        assert [await desk.crm(t) for t in talks] == [[slow], SENT[:1]]
        before = len(desk.hubspot.asked)
        await desk.round()
        assert len(desk.hubspot.asked) == before
        database.as_admin("update shop.crm_records set again_at = now() where tried is not null")
        await desk.round()
        assert await desk.crm(talks[0]) == SENT[:1]


@pytest.mark.parametrize(
    "problem",
    [
        trouble(401),
        trouble(403, "This app hasn't been granted all required scopes"),
        trouble(429, "You have reached your daily limit.", policyName="DAILY"),
        trouble(502),
        trouble(503),
        httpx2.Response(302, headers={"location": "https://elsewhere.example"}),
        httpx2.Response(200, text="<html>Down for maintenance</html>"),
        httpx2.Response(200, json=[]),
        httpx2.Response(200, json={"results": []}),
        httpx2.ConnectError("nobody there"),
    ],
    ids=lambda p: str(getattr(p, "status_code", "no line")),
)
async def test_when_hubspot_is_out_everything_waits(
    filing: OpenDesk, problem: httpx2.Response | Exception
) -> None:
    async with filing(*(says("Hello.") for _ in range(3))) as desk:
        talks = [await desk.start(customer) for customer in (DANA, PRIYA)]
        for talk in talks:
            await desk.say(talk, "Hello")
        desk.hubspot.trouble = [problem]
        with pytest.raises(Unreachable) as out:
            await desk.round()
        assert len(desk.hubspot.asked) == 1  # The second one was not even tried.
        reason = ("contact", None, "waiting", str(out.value))
        assert [await desk.crm(t) for t in talks] == [[reason]] * 2
        await desk.round()
        assert [await desk.crm(t) for t in talks] == [SENT[:1]] * 2
        # Whoever comes next only waits for the next round.
        next_one = await desk.start(TOM)
        await desk.say(next_one, "Hello")
        assert await desk.crm(next_one) == WAITING[:1]


async def test_an_account_without_a_pipeline_is_not_the_records_fault(filing: OpenDesk) -> None:
    async with filing(*a_sale()) as desk:
        talk = await desk.sells()
        pipelines, desk.hubspot.pipelines = desk.hubspot.pipelines, []
        await desk.round()
        with pytest.raises(Unreachable, match="no pipeline"):
            await desk.round()
        desk.hubspot.pipelines = pipelines
        await desk.round()
        assert await desk.crm(talk) == SENT


async def test_our_property_is_made_once(filing: OpenDesk) -> None:
    account = HubSpot()
    for _ in range(2):
        async with filing(*a_sale(), hubspot=account) as desk:
            await desk.sells()
            await desk.round()
            await desk.round()
    made = [path for method, path in account.asked if path.endswith("/properties/2026-09/deals")]
    assert len(made) == 1


async def test_two_shops_share_a_contact_and_no_deal(filing: OpenDesk) -> None:
    """Every visitor's copy has the same six customers, and HubSpot knows people by their email."""
    async with filing(*a_sale(*a_sale())) as desk:
        await desk.sells()
        await desk.enter()
        await desk.sells()
        await desk.round()
        await desk.round()
        # What the account has for a new deal was only asked about once.
        assert desk.hubspot.asked.count(("GET", "/crm/pipelines/2026-09/deals")) == 1
        assert len(desk.hubspot.contacts) == 1
        assert len(desk.hubspot.deals) == len(desk.hubspot.links) == 2


async def test_a_closed_shop_files_nothing(filing: OpenDesk, database: Database) -> None:
    async with filing(*a_sale()) as desk:
        await desk.sells()
        database.as_admin(
            "update shop.workspaces set expires_at = now() where id <> shop.template_workspace()"
        )
        await desk.round()
        assert desk.hubspot.asked == []
        assert database.as_admin("select id from shop.crm_due()") == []


async def test_a_shop_that_closes_halfway_stops_nobody(
    filing: OpenDesk, database: Database
) -> None:
    async with filing(says("Hello."), says("Hello.")) as desk:
        for _ in range(2):
            await desk.say(await desk.start(DANA), "Hello")
            await desk.enter()

        def close() -> None:
            database.as_admin(
                "update shop.workspaces set expires_at = now()"
                " where id <> shop.template_workspace()"
            )

        desk.hubspot.meanwhile = close
        await desk.round()
        assert len(desk.hubspot.wrote) == 1


async def test_one_shop_does_not_see_what_another_files(
    filing: OpenDesk, database: Database
) -> None:
    async with filing(*a_sale()) as desk:
        await desk.sells()
        await desk.round()
        with psycopg.connect(database.app) as conn:
            for shop, seen in ((database.new_shop(), 0), (_shop(database), 2)):
                conn.execute("select set_config('app.workspace_id', %s, true)", (str(shop),))
                assert len(conn.execute("select from shop.crm_wanted").fetchall()) == seen
                assert len(conn.execute("select from shop.crm_records").fetchall()) == seen // 2


async def test_without_a_key_nothing_leaves(shop: Open) -> None:
    def nobody(request: httpx2.Request) -> httpx2.Response:
        raise AssertionError(request.url)

    async with shop(Scripted(*a_sale()), transport=httpx2.MockTransport(nobody)) as visitor:
        talk = await visitor.start(DANA)
        await visitor.say(talk, "I want a machine for quilts.")
        assert visitor.app.state.records is None
        assert (await visitor.read(talk))["crm"] == []


@pytest.mark.parametrize("what", ["crm_records", "crm_wanted"])
def test_the_tools_cannot_see_what_was_filed(database: Database, what: str) -> None:
    query = sql.SQL("select from shop.{}").format(sql.Identifier(what))
    with (
        psycopg.connect(database.tools) as conn,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        conn.execute(query)


@pytest.mark.parametrize("what", ["crm_due", "untold_enquiries"])
def test_the_tools_cannot_look_across_shops(database: Database, what: str) -> None:
    query = sql.SQL("select from shop.{}()").format(sql.Identifier(what))
    with (
        psycopg.connect(database.tools) as conn,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        conn.execute(query)
