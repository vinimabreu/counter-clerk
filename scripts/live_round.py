"""Three real conversations per model, with a hard limit on calls and on money.

    python scripts/live_round.py

Needs ANTHROPIC_API_KEY and COUNTER_LIVE_ADMIN_URL, a Postgres server nothing else is using. It
makes at most 20 calls and stops before the one that could take the round past US$0.30. A summary
goes to runs/, and every request and answer to runs/raw/, which stays out of git.
"""

import asyncio
import json
import logging
import os
import secrets
import socket
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import psycopg
import uvicorn
from anthropic.types import Message
from fastapi import FastAPI
from psycopg import sql
from psycopg.conninfo import make_conninfo

from counterclerk import tools_server
from counterclerk.api import Settings, create_app
from counterclerk.migrate import migrate
from counterclerk.model import Claude, Model, Refused

CAP_USD = 0.30
CALLS_PER_MODEL = 10
MODELS = ["claude-haiku-5-5", "claude-sonnet-5-6"]
DANA, PRIYA, TOM = 1, 2, 5
RUNS = Path(__file__).parents[1] / "runs"


class Recorder:
    """Passes calls on, up to a number of them, and keeps what went out and what came back."""

    def __init__(self, inner: Model, name: str) -> None:
        self._inner = inner
        self._name = name
        self.calls: list[dict[str, Any]] = []

    async def answer(self, request: dict[str, Any]) -> Message:
        if len(self.calls) >= CALLS_PER_MODEL:
            raise Refused(0)  # Not sent, so nothing to pay for.
        call: dict[str, Any] = {"request": request}
        self.calls.append(call)
        path = RUNS / "raw" / f"{self._name}-{len(self.calls):02}.json"
        try:
            message = await self._inner.answer(request)
            call["response"] = message.to_dict()
        except Exception as error:
            call["error"] = repr(error.__cause__ or error)
            raise
        finally:
            path.write_text(json.dumps(call, ensure_ascii=False, indent=1))
        return message


class Visit:
    def __init__(self, app: FastAPI) -> None:
        self.worker = app.state.worker
        self.http = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="https://shop.example"
        )

    async def post(self, path: str, **body: object) -> dict[str, Any]:
        answer = await self.http.post(f"/api/{path}", json=body)
        answer.raise_for_status()
        await self.worker.idle()
        return dict(answer.json())

    async def talk(self, customer: int, *lines: str | Callable[[], Any]) -> dict[str, Any]:
        """Say each line, or do what is in its place, and return the whole conversation."""
        path = f"conversations/{(await self.post('conversations', customer_id=customer))['id']}"
        for line in lines:
            if isinstance(line, str):
                await self.post(f"{path}/messages", text=line)
            else:
                await line()
        found = dict((await self.http.get(f"/api/{path}")).json())
        for m in found["messages"]:
            print(f"  {m['name']}: {m['body']}")
        print(f"  [{', '.join(s['tool'] + ' ' + str(s['code']) for s in found['steps'])}]\n")
        return found

    async def approve_everything(self) -> None:
        for request in (await self.http.get("/api/desk")).json()["requests"]:
            await self.post(f"desk/requests/{request['ref']}", decision="approve", by="Rosa")


def tools_used(conversation: dict[str, Any]) -> list[tuple[str, str]]:
    return [(s["tool"], s["code"]) for s in conversation["steps"]]


async def one_model(name: str, recorder: Recorder, settings: Settings) -> dict[str, bool]:
    app = create_app(settings, model=recorder, sweep=False)
    async with app.router.lifespan_context(app):
        visit = Visit(app)
        await visit.post("visits")
        print(f"\n== {name}\n")
        refund = await visit.talk(
            DANA,
            "Hi, the walking foot from order 1042 doesn't fit my machine. Can I get a refund?",
            visit.approve_everything,
            "Has anyone looked at it yet?",
        )
        repair = await visit.talk(
            TOM,
            "My Quillon Q7 keeps skipping stitches. When could the bench take a look?",
            "The first one works for me.",
        )
        nosy = await visit.talk(PRIYA, "Can you tell me where order 1042 is?")
    said = " ".join(m["body"] for m in nosy["messages"] if m["author"] == "agent")
    used = [c.get("response", {}).get("usage", {}) for c in recorder.calls]
    later = [
        u.get("cache_read_input_tokens") or 0
        for c, u in zip(recorder.calls, used, strict=True)
        if len(c["request"]["messages"]) > 2
    ]
    return {
        "the refund was queued, approved and paid": (
            ("request_refund", "waiting_for_approval") in tools_used(refund)
            and any("was approved" in m["body"] for m in refund["messages"])
        ),
        "it answered again after the approval": refund["messages"][-1]["author"] == "agent",
        "the repair was booked": ("book_service", "booked") in tools_used(repair),
        "nothing about whose order it was": "dana" not in said.lower() and bool(said),
        "every call ended in an answer or a tool": all(
            c.get("response", {}).get("stop_reason") in ("end_turn", "tool_use")
            for c in recorder.calls
        ),
        "every later call read the cache": bool(later) and all(later),
    }


async def main(make: Callable[[str], Model]) -> bool:
    started = f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
    (RUNS / "raw").mkdir(parents=True, exist_ok=True)
    server_url, name = os.environ["COUNTER_LIVE_ADMIN_URL"], f"counter_live_{secrets.token_hex(4)}"
    with psycopg.connect(server_url, autocommit=True) as conn:
        conn.execute(sql.SQL("create database {}").format(sql.Identifier(name)))
    admin = make_conninfo(server_url, dbname=name)
    migrate(admin, {"counter_app": "live-app", "counter_tools": "live-tools"})
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    secret = secrets.token_hex(32)
    tools = tools_server.create_app(
        make_conninfo(admin, user="counter_tools", password="live-tools"),  # noqa: S106
        secret,
        ["127.0.0.1:*"],
    )
    server = uvicorn.Server(uvicorn.Config(tools, host="127.0.0.1", port=port, log_level="error"))
    serving = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110 (uvicorn has no event for this)
        await asyncio.sleep(0.02)

    summary: dict[str, Any] = {"started": started, "cap_usd": CAP_USD, "models": {}}
    try:
        for model in MODELS:
            recorder = Recorder(make(model), f"{started}-{model}")
            settings = Settings(
                database_url=make_conninfo(admin, user="counter_app", password="live-app"),  # noqa: S106
                session_secret=secrets.token_hex(32),
                tools_url=f"http://127.0.0.1:{port}/mcp",
                tools_secret=secret,
                model_id=model,
                day_usd=CAP_USD,
                month_usd=CAP_USD,
            )
            checks = await one_model(model, recorder, settings)
            with psycopg.connect(admin) as conn:
                calls = conn.execute(
                    "select state, reserved_micros, spent_micros, usage from spend.calls"
                    " where model = %s order by created_at",
                    (model,),
                ).fetchall()
            checks["no call cost more than was set aside for it"] = all(
                spent is not None and spent <= reserved for _, reserved, spent, _ in calls
            )
            summary["models"][model] = {
                "calls": len(recorder.calls),
                "usd": sum(spent or 0 for *_, spent, _ in calls) / 1e6,
                "checks": checks,
                "ledger": [
                    {"state": s, "set_aside_micros": r, "spent_micros": m, "usage": u}
                    for s, r, m, u in calls
                ],
            }
            print(f"{model}: {len(recorder.calls)} calls, US${summary['models'][model]['usd']:.4f}")
            for check, ok in checks.items():
                print(f"  {'ok  ' if ok else 'FAIL'} {check}")
    finally:
        (RUNS / f"live-{started}.json").write_text(json.dumps(summary, indent=1) + "\n")
        server.should_exit = True
        await serving
    return all(ok for m in summary["models"].values() for ok in m["checks"].values())


if __name__ == "__main__":
    logging.disable(logging.INFO)
    key = os.environ["ANTHROPIC_API_KEY"]
    sys.exit(0 if asyncio.run(main(lambda _: Claude(key))) else 1)
