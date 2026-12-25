import asyncio
import functools
import os
import secrets
import socket
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx2
import psycopg
import pytest
import uvicorn
from fakes import Postbox, Scripted, Visitor
from psycopg import sql
from psycopg.conninfo import make_conninfo

from counterclerk import agent as agent_module
from counterclerk import api, embed
from counterclerk.db import Pool, make_pool
from counterclerk.desk import Payments
from counterclerk.identity import Identity
from counterclerk.migrate import migrate
from counterclerk.tools_server import create_app

SECRET = "only-for-the-tests-" + "x" * 32
PASSWORDS = {"counter_app": "test-app", "counter_tools": "test-tools"}
DANA, PRIYA, MARCUS, ELENA, TOM, GRACE = range(1, 7)

type Open = Callable[..., AbstractAsyncContextManager[Visitor]]


@pytest.fixture(scope="session", autouse=True)
def no_network() -> Iterator[None]:
    """No test can reach the model API, whatever credentials this machine has."""
    real = socket.getaddrinfo

    def only_here(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host not in (None, "127.0.0.1", "localhost", "::1", b"127.0.0.1"):
            raise OSError(f"tests do not leave this machine: {host}")
        return real(host, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket, "getaddrinfo", only_here)
        yield


@pytest.fixture(scope="session")
def model() -> embed.Embedder:
    """The search model. It is 133 MB and not in the repository."""
    try:
        return embed.Embedder()
    except FileNotFoundError as missing:
        if os.environ.get("CI"):
            pytest.fail(str(missing))
        pytest.skip(str(missing))


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    return "asyncio"


@dataclass
class Database:
    admin: str
    app: str
    tools: str

    def as_admin(self, query: str, *args: object) -> list[tuple[object, ...]]:
        with psycopg.connect(self.admin, autocommit=True) as conn:
            cursor = conn.execute(query, args)
            return cursor.fetchall() if cursor.description else []

    def new_shop(self, ttl: timedelta = timedelta(hours=1)) -> UUID:
        workspace = uuid4()
        with psycopg.connect(self.app) as conn:
            conn.execute("select shop.clone_workspace(%s, %s)", (workspace, ttl))
        return workspace

    def talk(self, workspace: UUID, customer: int, channel: str = "chat") -> Identity:
        conversation = uuid4()
        with psycopg.connect(self.app) as conn:
            conn.execute("select set_config('app.workspace_id', %s, true)", (str(workspace),))
            conn.execute(
                "insert into shop.conversations (workspace_id, id, customer_id, channel)"
                " values (%s, %s, %s, %s)",
                (workspace, conversation, customer, channel),
            )
        return Identity(workspace, customer, conversation)

    def decide(self, who: Identity, query: str, *args: object) -> int:
        """Run a write the way the API does: its own role, inside this shop."""
        with psycopg.connect(self.app) as conn:
            conn.execute("select set_config('app.workspace_id', %s, true)", (str(who.workspace),))
            return conn.execute(query, args).rowcount


def set_up(admin: str, passwords: dict[str, str]) -> None:
    """Roles belong to the whole server. Another run of the tests on it may be setting them too."""
    for tries_left in reversed(range(20)):
        try:
            migrate(admin, passwords)
            return
        except psycopg.errors.InternalError_:
            if not tries_left:
                raise
            time.sleep(0.1)


@pytest.fixture(scope="session")
def database() -> Iterator[Database]:
    server = os.environ.get("COUNTER_TEST_ADMIN_URL")
    if not server:
        reason = "COUNTER_TEST_ADMIN_URL is not set"
        if os.environ.get("CI"):
            pytest.fail(reason)
        pytest.skip(reason)
    name = f"counter_test_{secrets.token_hex(4)}"
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(sql.SQL("create database {}").format(sql.Identifier(name)))
    admin = make_conninfo(server, dbname=name)
    set_up(admin, PASSWORDS)
    urls = {r: make_conninfo(admin, user=r, password=p) for r, p in PASSWORDS.items()}
    try:
        yield Database(admin, urls["counter_app"], urls["counter_tools"])
    finally:
        with psycopg.connect(server, autocommit=True) as conn:
            conn.execute(sql.SQL("drop database {} with (force)").format(sql.Identifier(name)))


@pytest.fixture
def shop_id(database: Database) -> UUID:
    return database.new_shop()


@pytest.fixture
async def pool(database: Database) -> AsyncIterator[Pool]:
    async with make_pool(database.tools, size=16) as pool:
        yield pool


@pytest.fixture(scope="session")
def tools_url(database: Database) -> Iterator[str]:
    """The real server on a real port, with the role it has in production."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    # Loaded by the first search, so that no other test needs the model.
    loaded = functools.cache(embed.Embedder)
    app = create_app(database.tools, SECRET, ["127.0.0.1:*"], lambda text: loaded().question(text))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=lambda: asyncio.run(server.serve()), daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            raise RuntimeError("the tools server did not start")
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def shop(database: Database, tools_url: str, monkeypatch: pytest.MonkeyPatch) -> Open:
    monkeypatch.setattr(agent_module, "RETRY_SECONDS", 0.0)

    @asynccontextmanager
    async def open_shop(
        model: Scripted,
        payments: Payments | None = None,
        post: Postbox | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
        **settings: Any,
    ) -> AsyncIterator[Visitor]:
        database.as_admin("truncate spend.calls, spend.visitors")
        defaults = {
            "database_url": database.app,
            "session_secret": "session-" + "x" * 32,
            "tools_url": tools_url,
            "tools_secret": SECRET,
            "model_id": "claude-haiku-5-5",
            "day_usd": 1.0,
            "month_usd": 10.0,
        }
        app = api.create_app(
            api.Settings.model_validate(defaults | settings),
            model=model,
            payments=payments,
            post=post,
            transport=transport,
            sweep=False,
        )
        async with app.router.lifespan_context(app):
            visitor = Visitor(app)
            await visitor.enter()
            yield visitor

    return open_shop
