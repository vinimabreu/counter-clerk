"""The counter's tools as an MCP server over Streamable HTTP.

The agent reaches the shop only through here, with the database role that can ask but not decide.
Who the customer is comes from the signed token on the request; no tool takes it as an argument.
"""

import os
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from datetime import date
from typing import Annotated

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations
from pydantic import AnyHttpUrl, Field
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route

from counterclerk import manuals, shop
from counterclerk.db import Pool, ShopClosed, make_pool
from counterclerk.identity import Identity, check_secret, verify

OrderNumber = Annotated[int, Field(ge=1, le=999_999, description="The order number, e.g. 1042.")]
Sku = Annotated[
    str,
    Field(pattern=r"^[A-Z0-9-]{3,16}$", description="The item code as another tool gave it."),
]
Reason = Annotated[
    str, Field(min_length=3, max_length=300, description="The customer's reason, in a sentence.")
]

READS = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITES = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
# For the panel and for anyone reading the tool list. The database is what enforces it.
NEEDS_APPROVAL = {"counter-clerk/needs-approval": True}


class ConversationToken:
    """Accepts only the tokens the API signs, one conversation each."""

    def __init__(self, secret: str) -> None:
        self._secret = check_secret(secret)

    async def verify_token(self, token: str) -> AccessToken | None:
        found = verify(token, self._secret)
        if found is None:
            return None
        who, expires_at = found
        return AccessToken(
            token=token,
            client_id="counter-clerk-api",
            scopes=[],
            expires_at=expires_at,
            subject=str(who.conversation),
            claims={"ws": who.workspace, "cus": who.customer, "conv": who.conversation},
        )


def _who() -> Identity:
    token = get_access_token()
    if token is None or token.claims is None:
        raise ToolError("No conversation is attached to this request.")
    return Identity(token.claims["ws"], token.claims["cus"], token.claims["conv"])


async def _answer[T](call: Awaitable[T]) -> T:
    try:
        return await call
    except ShopClosed:
        raise ToolError("This copy of the shop has closed. Nothing was changed.") from None


def build_tools(pool: Pool, secret: str, embed: manuals.Embed) -> MCPServer:
    server = MCPServer(
        "counter-clerk",
        instructions="Tools for the counter of Pennywhistle Sewing, a fictional shop.",
        token_verifier=ConversationToken(secret),
        auth=AuthSettings(
            issuer_url=AnyHttpUrl("https://counter-clerk.example"), resource_server_url=None
        ),
    )

    @server.tool(annotations=READS)
    async def find_order(order_number: OrderNumber) -> shop.OrderOutcome:
        """Look up one of this customer's orders: status, tracking, each item, whether it can still
        be returned and any refund or exchange already asked for."""
        return await _answer(shop.find_order(pool, _who(), order_number))

    @server.tool(annotations=READS)
    async def check_stock(
        query: Annotated[
            str, Field(min_length=2, max_length=60, description="Words from the name, or a code.")
        ],
    ) -> shop.StockOutcome:
        """Find machines, accessories and parts by name or code, with price and how many are on the
        shelf."""
        return await _answer(shop.check_stock(pool, _who(), query))

    @server.tool(annotations=READS)
    async def search_manuals(
        machine: Annotated[
            manuals.Machine, Field(description="The customer's own machine, not a similar one.")
        ],
        question: Annotated[
            str,
            Field(
                min_length=3,
                max_length=300,
                description="What they want to know, in a sentence, with any code on the screen.",
            ),
        ],
    ) -> manuals.ManualOutcome:
        """Look in one machine's manual: how to use, thread, clean or adjust it, and what a fault
        or a code on its screen means. Returns the closest pages, which may not have the answer."""
        return await _answer(manuals.search(pool, _who(), embed, machine, question))

    @server.tool(annotations=READS)
    async def list_service_slots(
        from_day: Annotated[
            date | None, Field(description="First day to look at, YYYY-MM-DD. Leave out for any.")
        ] = None,
    ) -> shop.SlotsOutcome:
        """The next free drop-off times at the repair bench, up to six."""
        return await _answer(shop.list_service_slots(pool, _who(), from_day))

    @server.tool(annotations=WRITES)
    async def book_service(
        slot_id: Annotated[int, Field(ge=1, description="From list_service_slots.")],
        machine: Annotated[
            str, Field(min_length=2, max_length=80, description="Brand and model being repaired.")
        ],
        problem: Annotated[
            str, Field(min_length=3, max_length=300, description="What it is doing wrong.")
        ],
    ) -> shop.BookingOutcome:
        """Book a repair drop-off in a free slot the customer has agreed to. One booking per
        machine; moving one takes a person."""
        return await _answer(shop.book_service(pool, _who(), slot_id, machine, problem))

    @server.tool(annotations=WRITES, meta=NEEDS_APPROVAL)
    async def request_refund(
        order_number: OrderNumber, sku: Sku, reason: Reason
    ) -> shop.RequestOutcome:
        """Put a refund for one order item in the approval queue. It does not pay anything: a person
        at the shop approves or turns it down."""
        return await _answer(shop.request_refund(pool, _who(), order_number, sku, reason))

    @server.tool(annotations=WRITES, meta=NEEDS_APPROVAL)
    async def request_exchange(
        order_number: OrderNumber,
        sku: Sku,
        reason: Reason,
        replacement_sku: Annotated[
            str | None,
            Field(
                pattern=r"^[A-Z0-9-]{3,16}$",
                description="Leave out for the same item. Another item must cost the same.",
            ),
        ] = None,
    ) -> shop.RequestOutcome:
        """Put an exchange for one order item in the approval queue. It does not send anything: a
        person at the shop approves or turns it down."""
        return await _answer(
            shop.request_exchange(pool, _who(), order_number, sku, reason, replacement_sku)
        )

    @server.tool(annotations=WRITES)
    async def open_sale(
        intended_use: Annotated[
            str, Field(min_length=3, max_length=300, description="What they want to sew or fix.")
        ],
        budget_usd: Annotated[
            int | None, Field(ge=1, le=100_000, description="Whole dollars, if they gave one.")
        ] = None,
        sku: Annotated[
            str | None,
            Field(pattern=r"^[A-Z0-9-]{3,16}$", description="The item they lean towards, if any."),
        ] = None,
    ) -> shop.SaleOutcome:
        """Note a customer who wants to buy, so the sales team follows up. One note per
        conversation; calling it again updates the note."""
        return await _answer(shop.open_sale(pool, _who(), intended_use, budget_usd, sku))

    @server.tool(annotations=WRITES)
    async def hand_to_person(
        summary: Annotated[
            str,
            Field(
                min_length=10,
                max_length=600,
                description="What the customer wants, what you checked and what is left to decide.",
            ),
        ],
    ) -> shop.Outcome:
        """Hand this conversation to a person at the shop. After this you cannot act in it."""
        return await _answer(shop.hand_to_person(pool, _who(), summary))

    return server


def create_app(
    database_url: str, secret: str, allowed_hosts: list[str], embed: manuals.Embed
) -> Starlette:
    pool = make_pool(database_url)
    mcp_app = build_tools(pool, secret, embed).streamable_http_app(
        stateless_http=True,
        json_response=True,
        max_request_body_size=64 * 1024,
        transport_security=TransportSecuritySettings(allowed_hosts=allowed_hosts),
    )

    async def health(_: Request) -> Response:
        async with pool.connection() as conn:
            await conn.execute("select 1")
        return JSONResponse({"ok": True})

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        async with pool, mcp_app.router.lifespan_context(mcp_app):
            yield

    return Starlette(routes=[Route("/health", health), Mount("/", mcp_app)], lifespan=lifespan)


def from_env() -> Starlette:
    # Imported here, so that only the server that searches needs the model and its runtime.
    from counterclerk.embed import Embedder

    env = os.environ
    hosts = env.get("TOOLS_ALLOWED_HOSTS", "127.0.0.1:*,localhost:*").split(",")
    return create_app(
        env["TOOLS_DATABASE_URL"], env["TOOLS_TOKEN_SECRET"], hosts, Embedder().question
    )
