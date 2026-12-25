"""Walk through the shop with no model in it: every line below is a real call to the MCP server.

    python scripts/walkthrough.py

Needs APP_DATABASE_URL, TOOLS_DATABASE_URL and a migrated database. It opens its own copy of the
shop and leaves it to expire.
"""

import asyncio
import logging
import os
import secrets
import socket
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx2
import psycopg
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from counterclerk.embed import Embedder
from counterclerk.identity import Identity, mint
from counterclerk.tools_server import create_app

APP, TOOLS = os.environ["APP_DATABASE_URL"], os.environ["TOOLS_DATABASE_URL"]
SECRET = secrets.token_hex(32)
DANA, PRIYA, TOM = 1, 2, 5


def as_api(workspace: UUID, statement: str, *args: object) -> None:
    with psycopg.connect(APP) as conn:
        conn.execute("select set_config('app.workspace_id', %s, true)", (str(workspace),))
        conn.execute(statement, args)


def open_conversation(workspace: UUID, customer: int) -> Identity:
    who = Identity(workspace, customer, uuid4())
    as_api(
        workspace,
        "insert into shop.conversations (workspace_id, id, customer_id, channel)"
        " values (%s, %s, %s, 'chat')",
        workspace,
        who.conversation,
        customer,
    )
    return who


async def call(url: str, who: Identity, tool: str, **arguments: object) -> dict[str, Any]:
    headers = {"authorization": f"Bearer {mint(who, SECRET)}"}
    async with (
        httpx2.AsyncClient(headers=headers, timeout=10) as http,
        Client(streamable_http_client(url, http_client=http)) as client,
    ):
        result = await client.call_tool(tool, arguments)
    answer = dict(result.structured_content or {})
    shown = ", ".join(str(v) for v in arguments.values())
    print(f"  {tool}({shown})\n    {answer['code']}: {answer['message']}")
    return answer


async def visit(url: str) -> None:
    with psycopg.connect(APP) as conn:
        shop = uuid4()
        conn.execute("select shop.clone_workspace(%s, %s)", (shop, timedelta(hours=1)))
    dana, priya, tom = (open_conversation(shop, c) for c in (DANA, PRIYA, TOM))
    refund = {"order_number": 1042, "sku": "FT-WALK", "reason": "does not fit my machine"}

    print("\nDana wants her money back for a walking foot.")
    await call(url, dana, "find_order", order_number=1042)
    await call(url, dana, "request_refund", **refund)
    print("\nShe asks again, and then asks to swap it instead.")
    await call(url, dana, "request_refund", **refund)
    await call(url, dana, "request_exchange", **refund)
    print("\nPriya tries Dana's order number.")
    await call(url, priya, "find_order", order_number=1042)
    print("\nPriya returns her own machine, which is above the shop's limit.")
    await call(url, priya, "request_refund", order_number=1039, sku="WF-450", reason="too loud")
    print("\nTom books the bench, then two customers want the same slot.")
    slots = (await call(url, tom, "list_service_slots"))["slots"]
    first = slots[0]["slot_id"]
    booking = {"slot_id": first, "machine": "Quillon Q7", "problem": "skips stitches"}
    await call(url, tom, "book_service", **booking)
    await call(url, priya, "book_service", **booking | {"machine": "Wrenfield 450"})
    print("\nA person takes over Dana's conversation. The tools stop writing in it.")
    as_api(shop, "update shop.conversations set state = 'person' where id = %s", dana.conversation)
    await call(url, dana, "open_sale", intended_use="a different foot")

    print("\nThe agent's database role tries to approve the refund itself.")
    with psycopg.connect(TOOLS) as conn:
        try:
            conn.execute("update shop.actions set status = 'approved'")
        except psycopg.errors.InsufficientPrivilege as refused:
            print(f"    Postgres: {refused.diag.message_primary}")


async def main() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    app = create_app(TOOLS, SECRET, ["127.0.0.1:*"], Embedder().question)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    serving = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110 (uvicorn has no event for this)
        await asyncio.sleep(0.02)
    try:
        await visit(f"http://127.0.0.1:{port}/mcp")
    finally:
        server.should_exit = True
        await serving


if __name__ == "__main__":
    logging.disable(logging.INFO)
    asyncio.run(main())
