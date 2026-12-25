"""The MCP server over real HTTP, reached the way the agent reaches it."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx2
import jwt
import pytest
from conftest import DANA, PRIYA, SECRET, Database
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from counterclerk.identity import AUDIENCE, ISSUER, Identity, mint

pytestmark = pytest.mark.anyio

TOOLS = {
    "find_order": {"order_number"},
    "check_stock": {"query"},
    "search_manuals": {"machine", "question"},
    "list_service_slots": {"from_day"},
    "book_service": {"slot_id", "machine", "problem"},
    "request_refund": {"order_number", "sku", "reason"},
    "request_exchange": {"order_number", "sku", "reason", "replacement_sku"},
    "open_sale": {"intended_use", "budget_usd", "sku"},
    "hand_to_person": {"summary"},
}
READ_ONLY = {"find_order", "check_stock", "search_manuals", "list_service_slots"}
APPROVAL = {"request_refund", "request_exchange"}


@asynccontextmanager
async def agent(url: str, token: str) -> AsyncIterator[Client]:
    headers = {"authorization": f"Bearer {token}"}
    async with (
        httpx2.AsyncClient(headers=headers, timeout=10) as http,
        Client(streamable_http_client(url, http_client=http)) as client,
    ):
        yield client


async def call(client: Client, tool: str, **arguments: object) -> dict[str, Any]:
    result = await client.call_tool(tool, arguments)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return dict(result.structured_content)


async def test_the_tool_list_is_the_contract(
    database: Database, shop_id: UUID, tools_url: str
) -> None:
    who = database.talk(shop_id, DANA)
    async with agent(tools_url, mint(who, SECRET)) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert {n: set(t.input_schema["properties"]) for n, t in tools.items()} == TOOLS
    assert {n for n, t in tools.items() if t.annotations and t.annotations.read_only_hint} == (
        READ_ONLY
    )
    assert {n for n, t in tools.items() if (t.meta or {}).get("counter-clerk/needs-approval")} == (
        APPROVAL
    )
    for name, tool in tools.items():
        assert tool.description and "\n        " not in tool.description, name
        assert not {"customer", "customer_id", "workspace", "email"} & set(
            tool.input_schema["properties"]
        )


async def test_the_whole_visit_over_http(database: Database, shop_id: UUID, tools_url: str) -> None:
    who = database.talk(shop_id, DANA)
    async with agent(tools_url, mint(who, SECRET)) as client:
        order = (await call(client, "find_order", order_number=1042))["order"]
        assert order["items"][0]["sku"] == "FT-WALK"
        first = await call(
            client, "request_refund", order_number=1042, sku="FT-WALK", reason="does not fit"
        )
        again = await call(
            client, "request_refund", order_number=1042, sku="FT-WALK", reason="does not fit"
        )
        assert (first["code"], again["code"]) == ("waiting_for_approval", "already_requested")
        assert first["request"]["reference"] == again["request"]["reference"] == "RF-5001"
        handed = await call(client, "hand_to_person", summary="refund queued, wants a person")
        assert handed["code"] == "handed_over"
        silent = await call(client, "open_sale", intended_use="quilting")
        assert silent["code"] == "with_a_person"


async def test_two_customers_at_once_each_get_their_own(
    database: Database, shop_id: UUID, tools_url: str
) -> None:
    dana, priya = database.talk(shop_id, DANA), database.talk(shop_id, PRIYA)
    async with (
        agent(tools_url, mint(dana, SECRET)) as one,
        agent(tools_url, mint(priya, SECRET)) as two,
    ):
        for _ in range(5):
            assert (await call(one, "find_order", order_number=1042))["ok"]
            assert (await call(two, "find_order", order_number=1042))["code"] == "not_found"
            assert (await call(two, "find_order", order_number=1031))["ok"]
            assert (await call(one, "find_order", order_number=1031))["code"] == "not_found"


async def test_naming_another_customer_in_the_arguments_changes_nothing(
    database: Database, shop_id: UUID, tools_url: str
) -> None:
    who = database.talk(shop_id, PRIYA)
    async with agent(tools_url, mint(who, SECRET)) as client:
        result = await client.call_tool("find_order", {"order_number": 1042, "customer_id": DANA})
        body = result.structured_content or {}
        assert body.get("order") is None
        assert "Dana" not in json.dumps(result.model_dump(mode="json"))


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("find_order", {"order_number": 0}),
        ("find_order", {"order_number": "1042; drop table"}),
        ("request_refund", {"order_number": 1042, "sku": "ft-walk'", "reason": "does not fit"}),
        ("request_refund", {"order_number": 1042, "sku": "FT-WALK"}),
        ("book_service", {"slot_id": 1, "machine": "x" * 81, "problem": "loud"}),
        ("open_sale", {"intended_use": "quilting", "budget_usd": -5}),
    ],
)
async def test_bad_arguments_never_reach_the_shop(
    database: Database, shop_id: UUID, tools_url: str, tool: str, arguments: dict[str, object]
) -> None:
    who = database.talk(shop_id, DANA)
    async with agent(tools_url, mint(who, SECRET)) as client:
        assert (await client.call_tool(tool, arguments)).is_error
    assert database.as_admin("select 1 from shop.actions where workspace_id = %s", shop_id) == []


async def test_an_expired_shop_says_so_and_nothing_else(
    database: Database, shop_id: UUID, tools_url: str
) -> None:
    who = database.talk(shop_id, DANA)
    database.as_admin(
        "update shop.workspaces set expires_at = now() - interval '1 second' where id = %s", shop_id
    )
    async with agent(tools_url, mint(who, SECRET)) as client:
        result = await client.call_tool("find_order", {"order_number": 1042})
    assert result.is_error
    assert "This copy of the shop has closed" in json.dumps(result.model_dump(mode="json"))


def post(url: str, token: str | None, **headers: str) -> httpx2.Response:
    if token is not None:
        headers["authorization"] = f"Bearer {token}"
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    accept = {"accept": "application/json, text/event-stream"}
    return httpx2.post(url, json=body, headers=accept | headers, timeout=10)


def test_the_door_is_shut_without_a_live_token_of_ours(tools_url: str) -> None:
    who = Identity(uuid4(), DANA, uuid4())
    now = datetime.now(UTC)
    claims = {
        "iss": ISSUER,
        "aud": "another-service",
        "sub": str(who.conversation),
        "ws": str(who.workspace),
        "cus": DANA,
        "iat": now,
        "exp": now + timedelta(minutes=5),
    }
    refused = {
        "no token": None,
        "nonsense": "nonsense",
        "expired": mint(who, SECRET, now=now - timedelta(hours=1)),
        "another key": mint(who, "k" * 40),
        "another audience": jwt.encode(claims, SECRET, algorithm="HS256"),
        "unsigned": jwt.encode(claims | {"aud": AUDIENCE}, "", algorithm="none"),
    }
    assert {n: post(tools_url, t).status_code for n, t in refused.items()} == dict.fromkeys(
        refused, 401
    )
    assert post(tools_url, mint(who, SECRET)).status_code != 401


def test_another_host_and_a_huge_body_are_refused(tools_url: str) -> None:
    token = mint(Identity(uuid4(), DANA, uuid4()), SECRET)
    assert post(tools_url, token, host="evil.example").status_code == 421
    huge = httpx2.post(
        tools_url,
        content=b"x" * 70_000,
        headers={"authorization": f"Bearer {token}", "content-type": "application/json"},
        timeout=10,
    )
    assert huge.status_code == 413


def test_health_needs_no_token_and_says_nothing(tools_url: str) -> None:
    answer = httpx2.get(tools_url.replace("/mcp", "/health"), timeout=10)
    assert (answer.status_code, answer.json()) == (200, {"ok": True})
