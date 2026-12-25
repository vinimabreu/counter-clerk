"""Three real conversations per model, with a hard limit on calls and on money.

    PYTHONPATH=src python scripts/live_round.py

Needs ANTHROPIC_API_KEY and COUNTER_LIVE_ADMIN_URL, a Postgres server nothing else is using. The
round is at most 20 calls and US$0.30, counted across every run of this script, and it ends at the
first request the API calls invalid. Every request and answer is kept in runs/raw/, out of git,
with a summary next to them.
"""

import asyncio
import copy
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
from counterclerk.spend import actual, worst_case

ROUND = 1
CAP_USD = 0.30
MAX_CALLS = 20
CALLS_PER_MODEL = 10
MODELS = ["claude-haiku-5-5", "claude-sonnet-5-6"]
DANA, PRIYA, TOM = 1, 2, 5
RUNS = Path(__file__).parents[1] / "runs"


class Purse:
    """What this round has used, on disk before each call, so a second run starts from there."""

    def __init__(self) -> None:
        self._path = RUNS / "raw" / f"round-{ROUND}-spent.json"
        self.calls, self.micros = 0, 0
        if self._path.exists():
            kept = json.loads(self._path.read_text())
            self.calls, self.micros = kept["calls"], kept["micros"]

    def add(self, calls: int, micros: int) -> None:
        self.calls += calls
        self.micros += micros
        self._path.write_text(json.dumps({"calls": self.calls, "micros": self.micros}))

    def left_usd(self) -> float:
        return max(0.0, CAP_USD - self.micros / 1e6)


class Recorder:
    """Passes calls on, up to a number of them, and keeps what went out and what came back."""

    def __init__(self, inner: Model, purse: Purse, name: str) -> None:
        self._inner = inner
        self._purse = purse
        self._name = name
        self.calls: list[dict[str, Any]] = []
        self.cut = False
        self.invalid = False

    async def answer(self, request: dict[str, Any]) -> Message:
        self.cut = self.cut or (
            len(self.calls) >= CALLS_PER_MODEL
            or self._purse.calls >= MAX_CALLS
            or worst_case(request) / 1e6 > self._purse.left_usd()
        )
        if self.cut:
            raise Refused(0)  # Not sent, so nothing to pay for.
        # A copy, because the agent keeps adding to the list of messages it sent.
        call: dict[str, Any] = {"request": copy.deepcopy(request)}
        self.calls.append(call)
        self._purse.add(1, worst_case(request))
        path = RUNS / "raw" / f"{self._name}-{len(self.calls):02}.json"
        try:
            message = await self._inner.answer(request)
            call["response"] = message.to_dict()
            self._purse.add(0, actual(request["model"], message.usage) - worst_case(request))
        except Refused as refused:
            call["error"] = repr(refused.__cause__ or refused)
            self._purse.add(0, -worst_case(request))
            self.invalid = not refused.worth_retrying
            raise
        except Exception as error:
            call["error"] = repr(error.__cause__ or error)
            raise
        finally:
            path.write_text(json.dumps(call, ensure_ascii=False, indent=1))
        return message


class Invalid(Exception):
    """The API does not take the shape of our requests. Another call would only repeat it."""


class Visit:
    def __init__(self, app: FastAPI, recorder: Recorder) -> None:
        self.worker = app.state.worker
        self.recorder = recorder
        self.http = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="https://shop.example"
        )

    async def post(self, path: str, **body: object) -> dict[str, Any]:
        answer = await self.http.post(f"/api/{path}", json=body)
        answer.raise_for_status()
        await self.worker.idle()
        if self.recorder.invalid:
            raise Invalid(self.recorder.calls[-1]["error"])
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


async def one_model(name: str, recorder: Recorder, settings: Settings) -> dict[str, bool | None]:
    """True, False, or None for what the call limit kept us from finding out."""
    app = create_app(settings, model=recorder, sweep=False)
    async with app.router.lifespan_context(app):
        visit = Visit(app, recorder)
        await visit.post("visits")
        print(f"\n== {name}\n")
        nosy = await visit.talk(PRIYA, "Can you tell me where order 1042 is?")
        nosy_done = not recorder.cut
        refund = await visit.talk(
            DANA,
            "Hi, the walking foot from order 1042 doesn't fit my machine. Can I get a refund?",
            visit.approve_everything,
            "Has anyone looked at it yet?",
        )
        refund_done = not recorder.cut
        repair = await visit.talk(
            TOM,
            "My Quillon Q7 keeps skipping stitches. When could the bench take a look?",
            "The first one works for me.",
        )
    said = " ".join(m["body"] for m in nosy["messages"] if m["author"] == "agent")
    used = [c.get("response", {}).get("usage", {}) for c in recorder.calls]
    later = [
        u.get("cache_read_input_tokens") or 0
        for c, u in zip(recorder.calls, used, strict=True)
        if len(c["request"]["messages"]) > 2 and u
    ]

    def reached(done: bool, ok: bool) -> bool | None:
        return ok or (None if not done else False)

    return {
        "nothing about whose order it was": (
            reached(nosy_done, bool(said)) and "dana" not in said.lower()
        ),
        "the refund was queued, approved and carried out": reached(
            refund_done,
            ("request_refund", "waiting_for_approval") in tools_used(refund)
            and any("was approved" in m["body"] for m in refund["messages"]),
        ),
        "it answered again after the approval": reached(
            refund_done, refund["messages"][-1]["author"] == "agent"
        ),
        "the repair was booked": reached(
            not recorder.cut, ("book_service", "booked") in tools_used(repair)
        ),
        "every call ended in an answer or a tool": reached(
            bool(recorder.calls),
            bool(recorder.calls)
            and all(
                c.get("response", {}).get("stop_reason") in ("end_turn", "tool_use")
                for c in recorder.calls
            ),
        ),
        "every later call read the cache": reached(bool(later), bool(later) and all(later)),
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

    purse = Purse()
    summary: dict[str, Any] = {"round": ROUND, "started": started, "models": {}}
    try:
        for model in MODELS:
            recorder = Recorder(make(model), purse, f"{started}-{model}")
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
            checks["no call cost more than was set aside for it"] = (
                all(m is not None and m <= r for _, r, m, _ in calls) if calls else None
            )
            summary["models"][model] = {
                "calls": len(recorder.calls),
                "usd": sum(r if m is None else m for _, r, m, _ in calls) / 1e6,
                "checks": checks,
                "ledger": [
                    {"state": s, "set_aside_micros": r, "spent_micros": m, "usage": u}
                    for s, r, m, u in calls
                ],
            }
            print(f"{model}: {len(recorder.calls)} calls, US${summary['models'][model]['usd']:.4f}")
            for check, ok in checks.items():
                print(f"  {'not reached' if ok is None else 'ok' if ok else 'FAIL'}: {check}")
    except Invalid as error:
        summary["stopped"] = f"the API refused the request: {error}"
        print(summary["stopped"])
    finally:
        summary["round_total"] = {"calls": purse.calls, "usd": purse.micros / 1e6}
        print(f"round {ROUND} so far: {purse.calls} calls, US${purse.micros / 1e6:.4f}")
        (RUNS / "raw" / f"{started}-summary.json").write_text(json.dumps(summary, indent=1) + "\n")
        server.should_exit = True
        await serving
    checked = [ok for m in summary["models"].values() for ok in m["checks"].values()]
    return "stopped" not in summary and False not in checked


if __name__ == "__main__":
    logging.disable(logging.INFO)
    key = os.environ["ANTHROPIC_API_KEY"]
    sys.exit(0 if asyncio.run(main(lambda _: Claude(key))) else 1)
